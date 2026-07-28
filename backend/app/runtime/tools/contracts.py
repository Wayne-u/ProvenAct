from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ValidationError

from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.execution_profile import ToolExecutionProfile, parallel_profile
from app.runtime.workspace.mutations import WorkspaceMutationReceipt


ToolResultKind = Literal["text", "evidence", "file_change", "execution", "control"]
ToolCapability = Literal[
    "workspace_read",
    "workspace_write",
    "process_execute",
    "network_read",
]
ToolCacheScope = Literal["none", "run"]
TOOL_PROTOCOL_VERSION = 3
ToolStopReason = Literal[
    "completed",
    "terminal_tool",
    "budget_exhausted",
    "round_limit",
    "policy_stop",
    "approval_required",
]
AgentMode = Literal["default", "plan"]


@dataclass(frozen=True)
class ToolContext:
    run_id: str
    call_id: str | None = None
    progress_sink: Callable[[str, str], Awaitable[None]] | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    preflight: dict[str, Any] = field(default_factory=dict)
    resource_versions: dict[str, str] = field(default_factory=dict)
    agent_mode: AgentMode = "default"

    async def report_progress(self, channel: str, text: str) -> None:
        if self.progress_sink and text:
            await self.progress_sink(channel, text)


@dataclass(frozen=True)
class DisplayField:
    label: str
    value: str | list[str]


@dataclass
class ToolResult:
    data: dict[str, Any]
    summary: str
    fields: list[DisplayField] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    model_payload: dict[str, Any] | None = None
    terminal_content: str = ""
    terminal: bool = False
    context_key: str = ""
    artifact_path: str = ""
    artifact_media_type: str = ""
    model_usages: list[dict[str, Any]] = field(default_factory=list)
    cache_paths: tuple[str, ...] = ()
    workspace_changes: tuple[str, ...] | None = None
    workspace_mutations: tuple[WorkspaceMutationReceipt, ...] = ()
    resource_versions: dict[str, str] = field(default_factory=dict)
    is_error: bool = False

    def visible_payload(self) -> dict[str, Any]:
        payload = dict(self.model_payload if self.model_payload is not None else self.data)
        if self.citations:
            payload["evidence"] = self.citations
        return payload


ToolHandler = Callable[[ToolContext, BaseModel], Awaitable[ToolResult]]
FieldFormatter = Callable[[BaseModel], list[DisplayField]]
ExecutionProfileResolver = Callable[
    [BaseModel, dict[str, Any]],
    ToolExecutionProfile,
]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    display_name: str
    description: str
    input_model: type[BaseModel]
    handler: ToolHandler
    format_parameters: FieldFormatter
    execution: ToolExecutionProfile = field(default_factory=parallel_profile)
    execution_resolver: ExecutionProfileResolver | None = None
    result_kind: ToolResultKind = "text"
    capabilities: frozenset[ToolCapability] = frozenset()
    budget_cost: int = 1
    cache_scope: ToolCacheScope = "none"
    exclusive_round: bool = False
    cache_resolver: Callable[[BaseModel, InvokedTool, BaseModel], InvokedTool | None] | None = None
    cache_aggregator: (
        Callable[[list[tuple[BaseModel, InvokedTool]], BaseModel], InvokedTool | None] | None
    ) = None
    repeatable: bool = False

    def __post_init__(self) -> None:
        if self.budget_cost < 0:
            raise ValueError("工具预算成本不能为负数")
        if self.execution.effect == "mutating" and self.cache_scope != "none":
            raise ValueError("修改型工具不能启用运行内缓存")
        if (self.cache_resolver or self.cache_aggregator) and self.cache_scope != "run":
            raise ValueError("缓存投影只适用于运行内缓存工具")

    def definition(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_model.model_json_schema(),
            },
        }

    def validate(self, arguments: dict[str, Any]) -> BaseModel:
        try:
            return self.input_model.model_validate(arguments)
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in exc.errors()
            )
            raise ToolFailure(f"工具参数无效：{details}") from exc

    @property
    def declared_effect(self) -> str:
        return self.execution.effect

    def resolve_execution(
        self,
        parameters: BaseModel,
        preflight_context: dict[str, Any] | None = None,
    ) -> ToolExecutionProfile:
        if self.execution_resolver is None:
            return self.execution
        profile = self.execution_resolver(parameters, dict(preflight_context or {}))
        if self.execution.effect == "read_only" and profile.effect == "mutating":
            raise RuntimeError(
                f"工具 {self.name} 的动态执行计划超出声明的 effect"
            )
        return profile


class ToolRegistry:
    def __init__(self, specs: list[ToolSpec]):
        names = [spec.name for spec in specs]
        if len(names) != len(set(names)):
            raise ValueError("工具注册表包含重复名称")
        self._specs = {spec.name: spec for spec in specs}

    def get(self, name: str) -> ToolSpec:
        spec = self._specs.get(name)
        if not spec:
            available = "、".join(sorted(self._specs)) or "无"
            raise ToolFailure(
                f"工具 {name or '<empty>'} 不在当前运行白名单中；可用工具：{available}"
            )
        return spec

    def definitions(
        self,
        remaining_budget: int | None = None,
        allowed_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        return [
            spec.definition()
            for spec in sorted(self._specs.values(), key=lambda item: item.name)
            if (remaining_budget is None or spec.budget_cost <= remaining_budget)
            and (allowed_names is None or spec.name in allowed_names)
        ]

    @property
    def names(self) -> set[str]:
        return set(self._specs)

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(self._specs.values())

    @property
    def has_budget_exempt_tools(self) -> bool:
        return any(spec.budget_cost == 0 for spec in self._specs.values())


@dataclass(frozen=True)
class InvokedTool:
    name: str
    display_name: str
    parameters: list[DisplayField]
    result: ToolResult


class ToolDecisionClient(Protocol):
    async def tool_decision_with_usage(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        **kwargs: Any,
    ) -> tuple[dict[str, Any], dict[str, Any]]: ...
