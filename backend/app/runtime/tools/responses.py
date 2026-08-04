from __future__ import annotations

from typing import Any

from app.runtime.internal_protocol import contains_internal_tool_protocol
from app.runtime.tools.context import ToolContextBuffer
from app.runtime.tools.outcome import tool_loop_outcome
from app.runtime.tools.state import (
    AssistantStreamObserver,
    AssistantStreamUpdate,
    ToolLoopOutcome,
    ToolLoopState,
)


async def finish_without_tools(
    state: ToolLoopState,
    buffer: ToolContextBuffer,
    decision: dict[str, Any],
    usage: dict[str, Any],
    *,
    finish_reason: str,
    tool_required: bool,
    resuming_pending_batch: bool,
    assistant_stream: AssistantStreamObserver | None,
) -> ToolLoopOutcome | None:
    if tool_required:
        raise RuntimeError("模型未按要求在首轮调用工具")
    content = (decision.get("content") or "").strip()
    if not content:
        if finish_reason != "length":
            return tool_loop_outcome(
                state,
                buffer,
                finish_reason=finish_reason,
                stop_reason="empty_response",
            )
        output_tokens = max(0, int(usage.get("output_tokens", 0) or 0))
        reasoning_tokens = max(0, int(usage.get("reasoning_tokens", 0) or 0))
        return tool_loop_outcome(
            state,
            buffer,
            finish_reason=finish_reason,
            stop_reason="output_exhausted",
            stop_detail=(
                f"reasoning_only:output_tokens={output_tokens}"
                f":reasoning_tokens={reasoning_tokens}"
            ),
        )
    if contains_internal_tool_protocol(content):
        if assistant_stream and not resuming_pending_batch:
            await assistant_stream(AssistantStreamUpdate("finished", content, "failed"))
        return tool_loop_outcome(
            state,
            buffer,
            content=content,
            finish_reason=finish_reason,
            stop_reason="completed",
        )
    if decision.get("_content_route") != "answer":
        if assistant_stream and not resuming_pending_batch:
            await assistant_stream(AssistantStreamUpdate("finished", content, "continued"))
        return None
    if assistant_stream and not resuming_pending_batch:
        await assistant_stream(AssistantStreamUpdate("finished", content, "answer"))
    return tool_loop_outcome(
        state,
        buffer,
        content=content,
        finish_reason=finish_reason,
        stop_reason="completed",
    )


def finish_after_tools(
    state: ToolLoopState,
    buffer: ToolContextBuffer,
    *,
    terminal_content: str,
    terminal_tool: str,
    policy_detail: str,
    finish_reason: str,
) -> ToolLoopOutcome | None:
    if terminal_content:
        return tool_loop_outcome(
            state,
            buffer,
            content=terminal_content,
            finish_reason=finish_reason,
            stop_reason="terminal_tool",
            terminated_by_tool=terminal_tool,
        )
    if policy_detail:
        return tool_loop_outcome(
            state,
            buffer,
            finish_reason=finish_reason,
            stop_reason="policy_stop",
            stop_detail=policy_detail,
        )
    return None
