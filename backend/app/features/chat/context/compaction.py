from __future__ import annotations

import json

from pydantic import ValidationError
from sqlalchemy import select

from app.core.config import get_settings
from app.ingestion.chunking import token_count
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.context import serialized_tokens, stable_prefix_hash
from app.features.models.client import ModelClient
from app.features.projects.models import Project
from app.features.projects.shell_policy import ShellPolicyFileError, load_shell_policy
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.tools.web_search import network_tools
from app.features.network.runtime import create_run_network_snapshot
from app.features.chat.context.pressure import ContextPressure, measure_chat_context_pressure
from app.features.chat.context.models import ContextFact, ContextGeneration
from app.features.chat.context.state import CompactionDraft, CompactionOutput
from app.features.chat.runs.models import ConversationRun
from app.features.chat.context.history import (
    run_handoff_message,
    run_history_turn,
)
from app.features.chat.context.compaction_commit import (
    CompactionResult,
    CompactionTurn,
    ContextCompactionError,
    apply_compaction,
)
from app.features.chat.api.schemas import RunReference
from app.features.chat.scope import knowledge_tool_scopes, resolve_run_scope


MIN_COMPACTION_OUTPUT_TOKENS = 4_000
COMPACTION_SERIALIZATION_RESERVE_TOKENS = 512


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
    workspace_specs = tuple(chat_workspace_tools(resolved.workspace, shell_enabled=shell_enabled))
    network_specs = tuple(
        network_tools(create_run_network_snapshot(session, conversation.project_id))
    )
    pressure = measure_chat_context_pressure(
        session,
        knowledge_scopes=knowledge_scopes,
        conversation=conversation,
        profile=profile,
        current_content=current_content,
        thinking_effort=thinking_effort,
        folder_ids=[
            folder_id for scope in knowledge_scopes for folder_id in scope.retrieval_folder_ids
        ],
        knowledge_required=resolved.snapshot.knowledge_explicit,
        workspace_paths=tuple(resolved.snapshot.workspace_paths),
        extra_tools=(*workspace_specs, *network_specs),
    )
    return pressure


def _active_turns(
    session,
    conversation: Conversation,
    generation: ContextGeneration,
) -> list[CompactionTurn]:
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
        run for run in runs if run.user_message_id in by_id and run.assistant_message_id in by_id
    ]
    active_runs.sort(key=lambda run: by_id[run.user_message_id].seq)
    return [
        CompactionTurn(
            run.id,
            by_id[run.user_message_id],
            by_id[run.assistant_message_id],
            run_history_turn(
                session,
                run,
                by_id[run.user_message_id],
                by_id[run.assistant_message_id],
                include_handoff=False,
            ),
            run_handoff_message(run),
        )
        for run in active_runs
    ]


def _protected_turns(turns: list[CompactionTurn], pressure: ContextPressure) -> int:
    settings = get_settings()
    hot_budget = min(
        settings.context_hot_tail_max_tokens,
        max(
            0,
            pressure.input_budget
            - pressure.fixed_tokens
            - settings.context_compact_reserve_tokens,
        ),
    )
    protected = 0
    used = 0
    for index in range(len(turns) - 1, -1, -1):
        messages = turns[index].context_messages(include_handoff=index == len(turns) - 1)
        tokens = serialized_tokens(messages)
        if protected >= 6 or used + tokens > hot_budget:
            break
        protected += 1
        used += tokens
    return min(protected, max(0, len(turns) - 1))


def _compaction_messages(
    generation: ContextGeneration,
    eligible: list[CompactionTurn],
    facts: list[ContextFact],
    latest_handoff: dict[str, str] | None,
) -> list[dict[str, str]]:
    dialogue = [
        {
            "run_id": turn.run_id,
            "user_message_id": turn.user.id,
            "assistant_message_id": turn.assistant.id,
            "messages": turn.messages,
        }
        for turn in eligible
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
        "latest_handoff": latest_handoff,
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
        output = CompactionDraft.model_validate_json(arguments["payload_json"]).to_output()
        recent_files = {
            *(item.text for item in output.current_state.active_files),
            *output.rollup.active_files,
        }
        if len(recent_files) > 5:
            raise ContextCompactionError("上下文压缩的活跃文件超过 5 个")
        if token_count(json.dumps(sorted(recent_files), ensure_ascii=False)) > 4_000:
            raise ContextCompactionError("上下文压缩的活跃文件超过 4000 tokens")
        return output
    except ValidationError as exc:
        issues = ", ".join(
            f"{'.'.join(map(str, item['loc']))}:{item['type']}"
            for item in exc.errors(include_url=False, include_input=False)[:5]
        )
        raise ContextCompactionError(f"上下文压缩 Schema 无效：{issues}") from exc
    except (TypeError, ValueError) as exc:
        raise ContextCompactionError("上下文压缩 payload_json 不是合法 JSON") from exc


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
        generation = session.get(ContextGeneration, conversation.current_generation_id)
        if not generation:
            raise ContextCompactionError("会话上下文 generation 无效")
        trigger_tokens = max(
            0,
            pressure.input_budget - settings.context_compact_reserve_tokens,
        )
        if not force and pressure.input_tokens < trigger_tokens:
            return CompactionResult(
                "not_needed", pressure.ratio, pressure.ratio, generation.generation
            )
        turns = _active_turns(session, conversation, generation)
        protected = _protected_turns(turns, pressure)
        eligible = turns[:-protected] if protected else turns
        tail = turns[-protected:] if protected else []
        if not eligible:
            if pressure.input_tokens > pressure.input_budget:
                raise ContextCompactionError("上下文超过输入上限且没有可压缩的已完成轮次")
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
        active_facts = (
            list(session.scalars(select(ContextFact).where(ContextFact.id.in_(active_fact_ids))))
            if active_fact_ids
            else []
        )
        messages = _compaction_messages(
            generation,
            eligible,
            active_facts,
            turns[-1].handoff,
        )
        tail_tokens = serialized_tokens(
            [
                message
                for index, turn in enumerate(tail)
                for message in turn.context_messages(include_handoff=index == len(tail) - 1)
            ]
        )
        fixed_without_semantic = pressure.fixed_tokens - pressure.semantic_tokens
        minimum_after_tokens = (
            fixed_without_semantic
            + tail_tokens
            + MIN_COMPACTION_OUTPUT_TOKENS
            + COMPACTION_SERIALIZATION_RESERVE_TOKENS
        )
        if minimum_after_tokens > pressure.input_budget:
            raise ContextCompactionError("固定上下文和最近原始轮次无法容纳最小压缩结果")
        target_input_tokens = max(
            trigger_tokens,
            minimum_after_tokens,
        )
        target_output_tokens = max(
            MIN_COMPACTION_OUTPUT_TOKENS,
            target_input_tokens
            - fixed_without_semantic
            - tail_tokens
            - COMPACTION_SERIALIZATION_RESERVE_TOKENS,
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

    def measure_after(session, conversation, measured_profile):
        return _request_context(
            session,
            conversation,
            measured_profile,
            current_content=current_content,
            thinking_effort=thinking_effort,
            references=references,
        )

    return apply_compaction(
        conversation_id,
        revision=revision,
        generation_id=generation_id,
        eligible=eligible,
        tail=tail,
        output=output,
        profile=detached_profile,
        pressure=pressure,
        target_input_tokens=target_input_tokens,
        reason="manual" if force else "pressure",
        usage=usage,
        prefix_hash=stable_prefix_hash(messages, [tool]),
        measure_after=measure_after,
    )
