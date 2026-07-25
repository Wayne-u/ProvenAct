from __future__ import annotations

from typing import Literal

from app.runtime.tools.citations import merge_citations
from app.runtime.tools.context import ToolContextBuffer
from app.runtime.tools.contracts import ToolStopReason
from app.runtime.tools.state import ToolLoopOutcome, ToolLoopState

ToolPolicy = Literal["disabled", "auto", "required"]


def tool_loop_outcome(
    state: ToolLoopState,
    buffer: ToolContextBuffer,
    *,
    content: str = "",
    finish_reason: str = "",
    stop_reason: ToolStopReason,
    stop_detail: str = "",
    terminated_by_tool: str = "",
) -> ToolLoopOutcome:
    state.citations = merge_citations(state.citations)
    return ToolLoopOutcome(
        state,
        content,
        buffer.messages,
        finish_reason,
        terminated_by_tool,
        stop_reason,
        stop_detail,
        buffer.tool_tokens,
    )
