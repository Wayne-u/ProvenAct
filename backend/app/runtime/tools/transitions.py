from __future__ import annotations

from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.failures import render_failure_payload
from app.runtime.tools.state import (
    AfterTool,
    AfterToolTransition,
    ToolActivity,
    ToolLoopState,
    ToolObserver,
)


async def apply_after_tool(
    after_tool: AfterTool | None,
    invoked,
    state: ToolLoopState,
    assistant_message: dict,
    tool_message: dict,
    max_context_tokens: int,
    observer: ToolObserver,
    *,
    call_id: str,
    tool_name: str,
    arguments: dict,
) -> tuple[str, dict, list[dict], bool]:
    if not after_tool:
        return "", tool_message, [], False
    try:
        transition = after_tool(
            invoked,
            state,
            assistant_message,
            tool_message,
            max_context_tokens,
        )
        if isinstance(transition, AfterToolTransition):
            return (
                transition.detail,
                tool_message,
                [dict(message) for message in transition.internal_messages],
                False,
            )
        return transition or "", tool_message, [], False
    except ToolFailure as exc:
        error = str(exc)
        await observer(
            ToolActivity(
                "failed",
                call_id,
                tool_name,
                arguments,
                error=error,
                error_code=exc.code,
            )
        )
        return (
            "",
            {
                "role": "tool",
                "tool_call_id": call_id,
                "content": render_failure_payload(exc),
            },
            [],
            True,
        )
