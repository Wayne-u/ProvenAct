from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy import select, update

from app.core.config import get_settings
from app.ingestion.chunking import token_count
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message, ModelProfile, uid
from app.runtime.context import stable_prefix_hash
from app.features.models.client import ModelClient
from app.features.projects.models import Project
from app.features.projects.shell_policy import ShellPolicyFileError, load_shell_policy
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.chat.context.budget import ContextPressure, measure_chat_context_pressure
from app.features.chat.context.models import (
    ContextFact,
    ContextGeneration,
    ContextSegment,
    ConversationBranch,
    ModelCallUsage,
)
from app.features.chat.context.state import CompactionDraft, CompactionOutput
from app.features.chat.runs.models import ConversationRun
from app.features.chat.context.history import ReceiptState, assistant_history_content
from app.features.chat.api.schemas import RunReference
from app.features.chat.scope import knowledge_tool_scopes, resolve_run_scope


class ContextCompactionError(RuntimeError):
    pass


class ContextCompactionConflict(ContextCompactionError):
    pass


MIN_COMPACTION_OUTPUT_TOKENS = 4_000


@dataclass(frozen=True)
class CompactionResult:
    status: str
    before_ratio: float
    after_ratio: float
    generation: int


@dataclass(frozen=True)
class _Turn:
    run_id: str
    user: Message
    assistant: Message
    assistant_content: str


def _request_context(
    session,
    conversation: Conversation,
    profile: ModelProfile,
    *,
    current_content: str,
    thinking_effort: str,
    references: list[RunReference],
) -> ContextPressure:
    resolved = resolve_run_scope(session, conversation.project_id, references)
    knowledge_scopes = knowledge_tool_scopes(resolved.snapshot, profile.id)
    project = session.get(Project, conversation.project_id)
    if not project:
        raise ContextCompactionError("项目不存在")
    try:
        shell_enabled = load_shell_policy(project).status == "valid"
    except ShellPolicyFileError:
        shell_enabled = False
    workspace_specs = tuple(
        chat_workspace_tools(resolved.workspace, shell_enabled=shell_enabled)
    )
    pressure = measure_chat_context_pressure(
        session,
        knowledge_scopes=knowledge_scopes,
        conversation=conversation,
        profile=profile,
        current_content=current_content,
        thinking_effort=thinking_effort,
        folder_ids=[
            folder_id
            for scope in knowledge_scopes
            for folder_id in scope.retrieval_folder_ids
        ],
        knowledge_required=resolved.snapshot.knowledge_explicit,
        workspace_paths=tuple(resolved.snapshot.workspace_paths),
        extra_tools=workspace_specs,
    )
    return pressure


def _active_turns(
    session,
    conversation: Conversation,
    generation: ContextGeneration,
) -> list[_Turn]:
    raw_ids = json.loads(generation.raw_tail_message_ids_json)
    if not raw_ids:
        return []
    messages = list(
        session.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation.id,
                Message.branch_id == conversation.current_branch_id,
                Message.id.in_(raw_ids),
            )
            .order_by(Message.seq)
        )
    )
    by_id = {message.id: message for message in messages}
    runs = list(
        session.scalars(
            select(ConversationRun).where(
                ConversationRun.conversation_id == conversation.id,
                ConversationRun.branch_id == conversation.current_branch_id,
                ConversationRun.status.in_(("succeeded", "failed", "canceled")),
            )
        )
    )
    active_runs = [
        run
        for run in runs
        if run.user_message_id in by_id and run.assistant_message_id in by_id
    ]
    active_runs.sort(key=lambda run: by_id[run.user_message_id].seq)
    receipt_state = ReceiptState()
    assistant_contents = {
        run.id: assistant_history_content(
            session,
            run,
            by_id[run.assistant_message_id],
            receipt_state,
        )
        for run in reversed(active_runs)
    }
    return [
        _Turn(
            run.id,
            by_id[run.user_message_id],
            by_id[run.assistant_message_id],
            assistant_contents[run.id],
        )
        for run in active_runs
    ]


def _protected_turns(turns: list[_Turn], pressure: ContextPressure) -> int:
    settings = get_settings()
    tail_budget = max(
        0,
        round(pressure.input_budget * settings.context_target_ratio)
        - (pressure.fixed_tokens - pressure.semantic_tokens)
        - MIN_COMPACTION_OUTPUT_TOKENS,
    )
    for protected in range(min(4, len(turns)), 0, -1):
        tail = [
            item
            for turn in turns[-protected:]
            for item in (
                {"role": "user", "content": turn.user.content},
                {"role": "assistant", "content": turn.assistant_content},
            )
        ]
        if token_count(json.dumps(tail, ensure_ascii=False)) <= tail_budget:
            return protected
    return 0


def _compaction_messages(
    generation: ContextGeneration,
    eligible: list[_Turn],
    facts: list[ContextFact],
) -> list[dict[str, str]]:
    dialogue = [
        item
        for turn in eligible
        for item in (
            {
                "message_id": turn.user.id,
                "run_id": turn.run_id,
                "role": "user",
                "content": turn.user.content,
            },
            {
                "message_id": turn.assistant.id,
                "run_id": turn.run_id,
                "role": "assistant",
                "content": turn.assistant_content,
            },
        )
    ]
    payload = {
        "existing_state": json.loads(generation.current_state_json),
        "existing_rollup": json.loads(generation.rollup_json),
        "existing_facts": [
            {
                "kind": fact.kind,
                "text": fact.text,
                "rationale": fact.rationale,
                "source_message_id": fact.source_message_id,
            }
            for fact in facts
        ],
        "dialogue": dialogue,
    }
    return [
        {
            "role": "system",
            "content": (
                "把给定旧对话压缩后，必须且只能调用一次 commit_context，"
                "并把完整结果作为 payload_json 字符串参数。"
                "current_state 必须完整反映当前目标、约束、"
                "偏好、决策、进度、验证、活跃文件、下一动作和不确定项；rollup 必须同时"
                "覆盖 existing_rollup 与本次 dialogue。只记录有消息证据的信息，source_message_ids "
                "必须来自输入。facts 以 existing_facts 为基础，只保留后续执行仍有价值的不可变事实。"
                "current_state 内容字段使用纯字符串；来源只写入 rollup 和 facts。"
                "不要输出正文、Markdown 或额外字段。"
            ),
        },
        {
            "role": "user",
            "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        },
    ]


def _compaction_tool() -> dict:
    schema = json.dumps(
        CompactionDraft.model_json_schema(),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return {
        "type": "function",
        "function": {
            "name": "commit_context",
            "description": "提交唯一的分代上下文压缩结果",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "payload_json": {
                        "type": "string",
                        "description": f"必须严格匹配此 JSON Schema：{schema}",
                    }
                },
                "required": ["payload_json"],
            },
        },
    }


def _parse_compaction_decision(decision: dict) -> CompactionOutput:
    calls = decision.get("tool_calls") or []
    if len(calls) != 1:
        raise ContextCompactionError("模型未返回唯一的上下文压缩调用")
    function = calls[0].get("function") or {}
    if function.get("name") != "commit_context":
        raise ContextCompactionError("模型返回了无效的上下文压缩工具")
    raw = function.get("arguments")
    try:
        arguments = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(arguments, dict) or set(arguments) != {"payload_json"}:
            raise ValueError("commit_context 参数无效")
        return CompactionDraft.model_validate_json(arguments["payload_json"]).to_output()
    except ValidationError as exc:
        issues = ", ".join(
            f"{'.'.join(map(str, item['loc']))}:{item['type']}"
            for item in exc.errors(include_url=False, include_input=False)[:5]
        )
        raise ContextCompactionError(f"上下文压缩 Schema 无效：{issues}") from exc
    except (TypeError, ValueError) as exc:
        raise ContextCompactionError("上下文压缩 payload_json 不是合法 JSON") from exc


def _after_tokens(
    output: CompactionOutput,
    tail: list[_Turn],
    *,
    fixed_tokens: int,
) -> int:
    raw_tail = [
        item
        for turn in tail
        for item in (
            {"role": "user", "content": turn.user.content},
            {"role": "assistant", "content": turn.assistant_content},
        )
    ]
    return fixed_tokens + token_count(
        json.dumps(
            {
                "state": output.current_state.model_dump(exclude_none=True),
                "rollup": output.rollup.model_dump(),
                "tail": raw_tail,
            },
            ensure_ascii=False,
        )
    )


def _state_source_ids(value: object) -> set[str]:
    if isinstance(value, dict):
        own = value.get("source_message_ids")
        sources = set(own) if isinstance(own, list) else set()
        for child in value.values():
            sources.update(_state_source_ids(child))
        return sources
    if isinstance(value, list):
        return set().union(*(_state_source_ids(child) for child in value)) if value else set()
    return set()


def _apply_compaction(
    conversation_id: str,
    *,
    revision: int,
    generation_id: str,
    eligible: list[_Turn],
    tail: list[_Turn],
    output: CompactionOutput,
    profile: ModelProfile,
    pressure: ContextPressure,
    reason: str,
    usage: dict,
    prefix_hash: str,
) -> CompactionResult:
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        parent = session.get(ContextGeneration, generation_id)
        if (
            not conversation
            or not parent
            or conversation.context_revision != revision
            or conversation.current_generation_id != generation_id
        ):
            raise ContextCompactionConflict("压缩期间会话上下文已变化")
        allowed_sources = set(
            session.scalars(
                select(Message.id).where(Message.conversation_id == conversation.id)
            )
        )
        referenced = _state_source_ids(output.current_state.model_dump())
        referenced.update(output.rollup.source_message_ids)
        referenced.update({
            fact.source_message_id for fact in output.facts if fact.source_message_id
        })
        if not referenced <= allowed_sources:
            raise ContextCompactionError("压缩结果引用了当前会话之外的消息")
        new_generation_id = uid()
        segment_id = uid()
        previous_fact_ids = json.loads(parent.active_fact_ids_json)
        previous_facts = list(
            session.scalars(select(ContextFact).where(ContextFact.id.in_(previous_fact_ids)))
        ) if previous_fact_ids else []
        existing_facts = {
            (fact.kind, fact.text, fact.rationale, fact.source_message_id): fact.id
            for fact in previous_facts
        }
        fact_ids = [
            existing_facts.get(
                (fact.kind, fact.text, fact.rationale, fact.source_message_id),
                uid(),
            )
            for fact in output.facts
        ]
        segment = ContextSegment(
            id=segment_id,
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=new_generation_id,
            start_seq=eligible[0].user.seq,
            end_seq=eligible[-1].assistant.seq,
            source_run_ids_json=json.dumps([turn.run_id for turn in eligible]),
            summary_json=output.rollup.model_dump_json(),
            token_count=token_count(output.rollup.model_dump_json()),
        )
        facts = [
            ContextFact(
                id=fact_id,
                conversation_id=conversation.id,
                kind=fact.kind,
                text=fact.text,
                rationale=fact.rationale,
                source_message_id=fact.source_message_id,
                created_generation_id=new_generation_id,
            )
            for fact_id, fact in zip(fact_ids, output.facts, strict=True)
            if fact_id not in existing_facts.values()
        ]
        after_tokens = _after_tokens(
            output,
            tail,
            fixed_tokens=pressure.fixed_tokens - pressure.semantic_tokens,
        )
        after_ratio = after_tokens / pressure.input_budget
        settings = get_settings()
        if after_ratio >= settings.context_compact_ratio:
            raise ContextCompactionError("上下文压缩结果未降至安全水位")
        stable = json.dumps(
            {
                "state": output.current_state.model_dump(exclude_none=True),
                "rollup": output.rollup.model_dump(),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        generation = ContextGeneration(
            id=new_generation_id,
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation=parent.generation + 1,
            parent_generation_id=parent.id,
            reason=reason,
            created_seq=eligible[-1].assistant.seq,
            compacted_through_seq=eligible[-1].assistant.seq,
            current_state_json=output.current_state.model_dump_json(exclude_none=True),
            rollup_json=json.dumps([output.rollup.model_dump()], ensure_ascii=False),
            active_fact_ids_json=json.dumps(fact_ids),
            segment_ids_json=json.dumps(
                [*json.loads(parent.segment_ids_json), segment_id]
            ),
            raw_tail_message_ids_json=json.dumps(
                [message.id for turn in tail for message in (turn.user, turn.assistant)]
            ),
            stable_prefix_hash=hashlib.sha256(stable.encode("utf-8")).hexdigest(),
            model_profile_id=profile.id,
            before_tokens=pressure.input_tokens,
            after_tokens=after_tokens,
            target_ratio=round(settings.context_target_ratio * 100),
            actual_ratio=round(after_ratio * 100),
            protected_floor=len(tail),
        )
        session.add(generation)
        session.flush()
        session.add(segment)
        session.add_all(facts)
        session.add(
            ModelCallUsage(
                conversation_id=conversation.id,
                run_id=f"context-compaction:{generation.id}",
                generation_id=generation.id,
                call_index=1,
                provider=profile.provider,
                model=profile.model,
                purpose="compaction",
                input_tokens=max(0, int(usage.get("input_tokens", 0) or 0)),
                cached_input_tokens=max(
                    0, int(usage.get("cached_input_tokens", 0) or 0)
                ),
                output_tokens=max(0, int(usage.get("output_tokens", 0) or 0)),
                latency_ms=max(0, int(usage.get("latency_ms", 0) or 0)),
                prefix_hash=prefix_hash,
                cold_start_reason="compaction_schema",
            )
        )
        session.flush()
        changed = session.execute(
            update(Conversation)
            .where(
                Conversation.id == conversation.id,
                Conversation.context_revision == revision,
                Conversation.current_generation_id == parent.id,
            )
            .values(
                current_generation_id=generation.id,
                context_revision=revision + 1,
            )
            .execution_options(synchronize_session=False)
        )
        if changed.rowcount != 1:
            session.rollback()
            raise ContextCompactionConflict("压缩提交时会话上下文已变化")
        branch = session.get(ConversationBranch, conversation.current_branch_id)
        if not branch:
            raise ContextCompactionError("当前分支不存在")
        branch.current_generation_id = generation.id
        session.commit()
        return CompactionResult(
            "compacted",
            pressure.ratio,
            after_ratio,
            generation.generation,
        )


async def maintain_context(
    conversation_id: str,
    *,
    current_content: str,
    thinking_effort: str,
    references: list[RunReference],
    profile_id: str | None = None,
    force: bool = False,
) -> CompactionResult:
    settings = get_settings()
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        if not conversation:
            raise ContextCompactionError("对话不存在")
        profile = session.get(
            ModelProfile,
            profile_id or conversation.chat_profile_id,
        )
        if not profile or not profile.is_enabled or profile.kind != "chat":
            raise ContextCompactionError("对话模型配置无效")
        pressure = _request_context(
            session,
            conversation,
            profile,
            current_content=current_content,
            thinking_effort=thinking_effort,
            references=references,
        )
        threshold = settings.context_target_ratio if force else settings.context_prune_ratio
        generation = session.get(ContextGeneration, conversation.current_generation_id)
        if not generation:
            raise ContextCompactionError("会话上下文 generation 无效")
        if pressure.ratio <= threshold:
            return CompactionResult("not_needed", pressure.ratio, pressure.ratio, generation.generation)
        turns = _active_turns(session, conversation, generation)
        if not force and pressure.ratio < settings.context_compact_ratio:
            return CompactionResult(
                "not_needed", pressure.ratio, pressure.ratio, generation.generation
            )
        protected = _protected_turns(turns, pressure)
        eligible = turns[:-protected] if protected else turns
        tail = turns[-protected:] if protected else []
        if not eligible:
            if pressure.ratio >= settings.context_hard_ratio:
                raise ContextCompactionError("上下文已达硬水位且没有可压缩的旧轮次")
            return CompactionResult(
                "not_needed", pressure.ratio, pressure.ratio, generation.generation
            )
        revision = conversation.context_revision
        generation_id = generation.id
        detached_profile = ModelProfile(
            id=profile.id,
            name=profile.name,
            kind=profile.kind,
            provider=profile.provider,
            base_url=profile.base_url,
            model=profile.model,
            context_window=profile.context_window,
            max_output_tokens=profile.max_output_tokens,
            api_key_ref=profile.api_key_ref,
            is_enabled=profile.is_enabled,
        )
        active_fact_ids = json.loads(generation.active_fact_ids_json)
        active_facts = list(
            session.scalars(
                select(ContextFact).where(ContextFact.id.in_(active_fact_ids))
            )
        ) if active_fact_ids else []
        messages = _compaction_messages(generation, eligible, active_facts)
        tail_tokens = token_count(
            json.dumps(
                [
                    item
                    for turn in tail
                    for item in (
                        {"role": "user", "content": turn.user.content},
                        {"role": "assistant", "content": turn.assistant_content},
                    )
                ],
                ensure_ascii=False,
            )
        )
        target_output_tokens = max(
            MIN_COMPACTION_OUTPUT_TOKENS,
            round(pressure.input_budget * settings.context_target_ratio)
            - (pressure.fixed_tokens - pressure.semantic_tokens)
            - tail_tokens,
        )

    tool = _compaction_tool()
    decision, usage = await ModelClient(detached_profile).tool_decision_with_usage(
        messages,
        [tool],
        max_tokens=min(
            detached_profile.max_output_tokens or 4_000,
            target_output_tokens,
        ),
        thinking_effort="off",
        tool_choice="required",
    )
    try:
        output = _parse_compaction_decision(decision)
    except ContextCompactionError as exc:
        raise ContextCompactionError(
            f"{exc}（finish_reason={usage.get('finish_reason', '')}, "
            f"output_tokens={int(usage.get('output_tokens', 0) or 0)}）"
        ) from exc
    return _apply_compaction(
        conversation_id,
        revision=revision,
        generation_id=generation_id,
        eligible=eligible,
        tail=tail,
        output=output,
        profile=detached_profile,
        pressure=pressure,
        reason="manual" if force else "pressure",
        usage=usage,
        prefix_hash=stable_prefix_hash(messages, [tool]),
    )
