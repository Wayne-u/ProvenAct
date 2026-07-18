from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from sqlalchemy import select, update

from ...core.config import get_settings
from ...ingestion.chunking import token_count
from ...persistence.database import SessionLocal
from ...persistence.models import Conversation, Message, ModelProfile, uid
from ..models.client import ModelClient
from ..projects.models import Project
from ..projects.shell_policy import ShellPolicyFileError, load_shell_policy
from ..tools.workspace_tools import chat_workspace_tools
from .context_budget import ContextPressure, measure_chat_context_pressure
from .context_models import ContextFact, ContextGeneration, ContextSegment, ConversationBranch
from .context_state import CompactionOutput
from .models import ConversationRun
from .schemas import RunReference
from .scope import knowledge_tool_scopes, resolve_run_scope


class ContextCompactionError(RuntimeError):
    pass


class ContextCompactionConflict(ContextCompactionError):
    pass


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
    turns = [
        _Turn(run.id, by_id[run.user_message_id], by_id[run.assistant_message_id])
        for run in runs
        if run.user_message_id in by_id and run.assistant_message_id in by_id
    ]
    return sorted(turns, key=lambda turn: turn.user.seq)


def _protected_turns(turns: list[_Turn], pressure: ContextPressure) -> int:
    protected = min(4, len(turns))
    if protected <= 2:
        return protected
    tail = [
        {"role": message.role, "content": message.content}
        for turn in turns[-protected:]
        for message in (turn.user, turn.assistant)
    ]
    if token_count(json.dumps(tail, ensure_ascii=False)) > pressure.input_budget * 0.4:
        return 2
    return protected


def _compaction_messages(
    generation: ContextGeneration,
    eligible: list[_Turn],
    facts: list[ContextFact],
) -> list[dict[str, str]]:
    dialogue = [
        {
            "message_id": message.id,
            "run_id": turn.run_id,
            "role": message.role,
            "content": message.content,
        }
        for turn in eligible
        for message in (turn.user, turn.assistant)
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
                "把给定旧对话压缩为严格 JSON。current_state 必须完整反映当前目标、约束、"
                "偏好、决策、进度、验证、活跃文件、下一动作和不确定项；rollup 必须同时"
                "覆盖 existing_rollup 与本次 dialogue。只记录有消息证据的信息，source_message_ids "
                "必须来自输入。facts 以 existing_facts 为基础，只保留后续执行仍有价值的不可变事实。"
                "不要输出 Markdown 或额外字段。"
            ),
        },
        {
            "role": "user",
            "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        },
    ]


def _after_tokens(
    output: CompactionOutput,
    tail: list[_Turn],
    *,
    fixed_tokens: int,
) -> int:
    raw_tail = [
        {"role": message.role, "content": message.content}
        for turn in tail
        for message in (turn.user, turn.assistant)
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
            return CompactionResult(
                "not_needed", pressure.ratio, pressure.ratio, generation.generation
            )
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
            return CompactionResult("not_needed", pressure.ratio, pressure.ratio, generation.generation)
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
                    {"role": message.role, "content": message.content}
                    for turn in tail
                    for message in (turn.user, turn.assistant)
                ],
                ensure_ascii=False,
            )
        )
        target_output_tokens = max(
            512,
            round(pressure.input_budget * settings.context_target_ratio)
            - (pressure.fixed_tokens - pressure.semantic_tokens)
            - tail_tokens,
        )

    content, _usage = await ModelClient(detached_profile).complete_with_usage(
        messages,
        temperature=0,
        max_tokens=min(
            detached_profile.max_output_tokens or 4_000,
            target_output_tokens,
        ),
        thinking_enabled=False,
        thinking_effort="off",
        response_format={"type": "json_object"},
    )
    try:
        output = CompactionOutput.model_validate_json(content)
    except ValueError as exc:
        raise ContextCompactionError("模型返回的上下文压缩数据无效") from exc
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
    )
