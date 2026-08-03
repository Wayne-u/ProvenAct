from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.core.config import get_settings
from app.features.chat.context.compaction_prompt import (
    compaction_messages_from_dialogue,
    compaction_tool,
    parse_compaction_decision,
)
from app.features.models.client import ModelClient
from app.persistence.database import SessionLocal
from app.runtime.context import stable_prefix_hash
from app.runtime.tools.state import ToolLoopState
from app.runtime.usage import add_model_usage

from . import context_epoch
from .context_epoch import ContextEpochResult
from .context_projection import (
    compact_old_tool_results,
    compact_retry_dialogue,
    is_context_length_error,
)
from .events import add_event
from .models import ConversationRun


@dataclass(frozen=True)
class ContextEpochAttempt:
    status: Literal["skipped", "compacted", "failed"]
    result: ContextEpochResult | None = None
    error: str = ""


def _record_failure(run_id: str, error: Exception) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status != "running":
            return
        if run.current_activity == "正在压缩上下文":
            run.current_activity = "模型正在判断是否需要工具"
        add_event(
            session,
            run.id,
            "context_compaction_failed",
            "上下文 Epoch 创建失败，已保留原上下文",
            status="failed",
            detail=str(error),
        )
        session.commit()


async def _request_compaction(client, plan, state, dialogue):
    tool = compaction_tool()
    messages = compaction_messages_from_dialogue(
        plan.generation,
        [
            {
                "run_id": plan.run_id,
                "user_message_id": plan.user_message_id,
                "assistant_message_id": plan.assistant_message_id,
                "raw_message_ids": plan.raw_message_ids,
                "messages": dialogue,
            }
        ],
        plan.facts,
    )
    decision, usage = await client.tool_decision_with_usage(
        messages,
        [tool],
        max_tokens=plan.target_output_tokens,
        thinking_effort="off",
        tool_choice="required",
    )
    add_model_usage(state, usage)
    state.call_usages.append(
        {
            **usage,
            "purpose": "compaction",
            "prefix_hash": stable_prefix_hash(messages, [tool]),
        }
    )
    return parse_compaction_decision(decision, plan.working_set_evidence)


async def advance_context_epoch(
    run_id: str,
    client: ModelClient,
    state: ToolLoopState,
) -> ContextEpochAttempt:
    try:
        semantic_disabled = state.context_compaction_failures >= 3
        trigger, _target = context_epoch.compaction_watermarks(state.input_limit)
        pressure_tokens = context_epoch.active_context_tokens(state)
        pressure_reached = pressure_tokens >= trigger
        if pressure_reached:
            prefix_before = stable_prefix_hash(state.initial_messages, [])
            projection = compact_old_tool_results(
                run_id,
                state,
                recent_tokens=get_settings().agent_context_compaction_recent_raw_tokens,
            )
            if stable_prefix_hash(state.initial_messages, []) != prefix_before:
                raise RuntimeError("工具结果整理修改了静态系统前缀")
            if projection.changed:
                context_epoch.persist_active_context(run_id, state)
        if semantic_disabled:
            return ContextEpochAttempt("skipped")
        plan = context_epoch._load_plan(
            run_id,
            state,
            pressure_reached=pressure_reached,
            pressure_tokens=pressure_tokens,
        )
        if not plan:
            return ContextEpochAttempt("skipped")
        try:
            output = await _request_compaction(client, plan, state, plan.dialogue)
        except Exception as error:
            if not is_context_length_error(error):
                raise
            output = await _request_compaction(
                client,
                plan,
                state,
                compact_retry_dialogue(plan.dialogue),
            )
        result = context_epoch._commit_epoch(plan, state, output)
    except Exception as error:
        state.context_compaction_failures += 1
        _record_failure(run_id, error)
        return ContextEpochAttempt("failed", error=str(error))
    state.context_compaction_failures = 0
    return ContextEpochAttempt("compacted", result=result)
