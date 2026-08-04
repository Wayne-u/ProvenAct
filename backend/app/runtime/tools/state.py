from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from app.runtime.tools.contracts import InvokedTool, ToolStopReason


FINAL_ANSWER_STREAM_MARKER = "<provenact-final-answer>"


@dataclass(frozen=True)
class ToolActivity:
    phase: Literal["planned", "started", "progress", "finished", "deferred", "failed"]
    call_id: str
    tool_name: str
    arguments: dict[str, Any]
    invoked: InvokedTool | None = None
    error: str = ""
    error_code: str = ""
    progress_channel: str = ""
    progress_text: str = ""
    counts_toward_budget: bool = True


@dataclass(frozen=True)
class AssistantStreamUpdate:
    phase: Literal["started", "delta", "finished"]
    text: str = ""
    disposition: Literal["streaming", "answer", "continued", "canceled", "failed"] = (
        "streaming"
    )


@dataclass(frozen=True)
class PendingPreflight:
    guard: dict[str, Any]
    tool: dict[str, Any]

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "PendingPreflight":
        if set(value) != {"guard", "tool"}:
            raise TypeError("审批检查点 preflight 必须分别包含 guard 和 tool")
        guard = value["guard"]
        tool = value["tool"]
        if not isinstance(guard, dict) or not isinstance(tool, dict):
            raise TypeError("审批检查点 preflight 评估必须是对象")
        return cls(guard=dict(guard), tool=dict(tool))


@dataclass(frozen=True)
class AfterToolTransition:
    detail: str = ""
    internal_messages: tuple[dict[str, Any], ...] = ()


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
    call_usages: list[dict[str, Any]] = field(default_factory=list)
    prefix_hash: str = ""
    tool_calls_used: int = 0
    round_index: int = 0
    group_seq: int = 0
    call_fingerprint_counts: dict[str, int] = field(default_factory=dict)
    invalid_call_fingerprints: list[str] = field(default_factory=list)
    pending_assistant: dict[str, Any] | None = None
    pending_calls: list[dict[str, Any]] = field(default_factory=list)
    pending_approvals: list[dict[str, Any]] = field(default_factory=list)
    pending_occurrences: dict[str, int] = field(default_factory=dict)
    pending_preflights: dict[str, PendingPreflight] = field(default_factory=dict)
    pending_finish_reason: str = ""
    active_skill: dict[str, Any] | None = None
    tool_allowlist: list[str] | None = None
    skill_load_count: int = 0
    task_statuses: dict[str, str] = field(default_factory=dict)
    task_observation_ids: list[str] = field(default_factory=list)
    head_inputs: list[dict[str, Any]] = field(default_factory=list)
    guidance_ids: list[str] = field(default_factory=list)
    guidance_response_pending: bool = False
    input_limit: int = 0
    tool_schema_tokens: int = 0
    tool_schema_hash: str = ""
    resource_versions: dict[str, str] = field(default_factory=dict)
    context_epoch: int = 0
    context_compaction_failures: int = 0
    epoch_resume_paths: list[str] = field(default_factory=list)
    lineage_epoch: int = 0
    lineage_message_count: int = 0
    lineage_prefix_hash: str = ""
    lineage_input_tokens: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def preflight_contexts(
        self,
        layer: Literal["guard", "tool"],
    ) -> dict[str, dict[str, Any]]:
        return {
            call_id: getattr(item, layer).get("execution_context") or {}
            for call_id, item in self.pending_preflights.items()
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ToolLoopState":
        restored = dict(value)
        pending = restored.get("pending_preflights") or {}
        if not isinstance(pending, dict):
            raise TypeError("审批检查点 pending_preflights 必须是对象")
        restored["pending_preflights"] = {
            str(call_id): PendingPreflight.from_dict(item)
            for call_id, item in pending.items()
            if isinstance(item, dict)
        }
        if len(restored["pending_preflights"]) != len(pending):
            raise TypeError("审批检查点包含无效 preflight")
        return cls(**restored)


@dataclass
class ToolLoopOutcome:
    state: ToolLoopState
    content: str
    messages: list[dict[str, Any]]
    finish_reason: str = ""
    terminated_by_tool: str = ""
    stop_reason: ToolStopReason = "round_limit"
    stop_detail: str = ""
    active_tool_context_tokens: int = 0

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
NarrativeObserver = Callable[[str], Awaitable[None]]
AssistantStreamObserver = Callable[[AssistantStreamUpdate], Awaitable[None]]
AfterTool = Callable[
    [InvokedTool, ToolLoopState, dict[str, Any], dict[str, Any], int],
    str | AfterToolTransition | None,
]
StateObserver = Callable[[ToolLoopState, int], Awaitable[None]]
BoundaryAck = Callable[[], Awaitable[None]]


@dataclass(frozen=True)
class BoundaryUpdate:
    messages: list[dict[str, Any]]
    ack: BoundaryAck | None = None


BoundaryInput = Callable[[ToolLoopState], Awaitable[BoundaryUpdate]]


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


async def observe_assistant_stream_durably(
    observer: AssistantStreamObserver,
    update: AssistantStreamUpdate,
) -> None:
    observation = asyncio.create_task(observer(update))
    try:
        await asyncio.shield(observation)
    except asyncio.CancelledError:
        await observation
        raise
