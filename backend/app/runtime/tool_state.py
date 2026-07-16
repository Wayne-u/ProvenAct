from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from .tool_contracts import InvokedTool, ToolStopReason


@dataclass(frozen=True)
class ToolActivity:
    phase: Literal["started", "progress", "finished", "failed"]
    call_id: str
    tool_name: str
    arguments: dict[str, Any]
    invoked: InvokedTool | None = None
    error: str = ""
    cached: bool = False
    progress_channel: str = ""
    progress_text: str = ""


@dataclass
class ToolLoopState:
    initial_messages: list[dict[str, Any]]
    groups: list[dict[str, Any]] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    evidence_ids: dict[str, str] = field(default_factory=dict)
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_input_tokens: int = 0
    model_calls: int = 0
    peak_input_tokens: int = 0
    tool_calls_used: int = 0
    round_index: int = 0
    call_counts: dict[str, int] = field(default_factory=dict)
    pending_assistant: dict[str, Any] | None = None
    pending_calls: list[dict[str, Any]] = field(default_factory=list)
    pending_approvals: list[dict[str, Any]] = field(default_factory=list)
    pending_occurrences: dict[str, int] = field(default_factory=dict)
    pending_preflights: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_finish_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ToolLoopState":
        return cls(**value)


@dataclass
class ToolLoopOutcome:
    state: ToolLoopState
    content: str
    messages: list[dict[str, Any]]
    finish_reason: str = ""
    terminated_by_tool: str = ""
    stop_reason: ToolStopReason = "round_limit"
    stop_detail: str = ""
    tool_current_tokens: int = 0

    @property
    def citations(self) -> list[dict[str, Any]]:
        return self.state.citations

    @property
    def input_tokens(self) -> int:
        return self.state.input_tokens

    @property
    def output_tokens(self) -> int:
        return self.state.output_tokens

    @property
    def reasoning_tokens(self) -> int:
        return self.state.reasoning_tokens

    @property
    def cached_input_tokens(self) -> int:
        return self.state.cached_input_tokens

    @property
    def model_calls(self) -> int:
        return self.state.model_calls

    @property
    def peak_input_tokens(self) -> int:
        return self.state.peak_input_tokens

    @property
    def tool_calls_used(self) -> int:
        return self.state.tool_calls_used


ToolObserver = Callable[[ToolActivity], Awaitable[None]]
AfterTool = Callable[[InvokedTool, ToolLoopState], str | None]


async def observe_finished_durably(
    observer: ToolObserver,
    activity: ToolActivity,
) -> None:
    observation = asyncio.create_task(observer(activity))
    try:
        await asyncio.shield(observation)
    except asyncio.CancelledError:
        await observation
        raise
