from __future__ import annotations

from app.runtime.tools.context import ToolContextBuffer, build_context_buffer
from app.runtime.tools.state import (
    AssistantStreamObserver,
    AssistantStreamUpdate,
    BoundaryInput,
    StateObserver,
    ToolLoopState,
)


async def apply_boundary_inputs(
    callback: BoundaryInput | None,
    state: ToolLoopState,
) -> bool:
    if callback is None:
        return False
    messages = await callback(state)
    if not messages:
        return False
    if any(message.get("role") != "user" for message in messages):
        raise ValueError("运行时边界输入必须使用 user 消息")
    if state.groups:
        state.groups[-1].setdefault("internal_messages", []).extend(messages)
    else:
        state.head_inputs.extend(messages)
    return True


async def refresh_boundary_context(
    callback: BoundaryInput | None,
    state: ToolLoopState,
    observer: StateObserver | None,
    buffer: ToolContextBuffer,
    *,
    max_context_tokens: int,
    max_tool_tokens: int,
) -> ToolContextBuffer | None:
    if not await apply_boundary_inputs(callback, state):
        return None
    if observer:
        await observer(state, buffer.tool_tokens)
    refreshed = build_context_buffer(
        state,
        max_context_tokens=max_context_tokens,
        max_tool_tokens=max_tool_tokens,
    )
    refreshed.ensure_within_limits()
    return refreshed


async def refresh_after_decision(
    callback: BoundaryInput | None,
    state: ToolLoopState,
    observer: StateObserver | None,
    buffer: ToolContextBuffer,
    decision: dict,
    assistant_stream: AssistantStreamObserver | None,
    *,
    max_context_tokens: int,
    max_tool_tokens: int,
) -> ToolContextBuffer | None:
    refreshed = await refresh_boundary_context(
        callback,
        state,
        observer,
        buffer,
        max_context_tokens=max_context_tokens,
        max_tool_tokens=max_tool_tokens,
    )
    if refreshed and assistant_stream:
        await assistant_stream(
            AssistantStreamUpdate(
                "finished", (decision.get("content") or "").strip(), "continued"
            )
        )
    return refreshed
