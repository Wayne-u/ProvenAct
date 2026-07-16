from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from .tool_contracts import InvokedTool, ToolContext, ToolRegistry, ToolSpec

if TYPE_CHECKING:
    from .tool_policy import PolicyEvaluation, ToolPolicy


ArtifactWriter = Callable[[str, str, dict[str, Any]], str]


@dataclass(frozen=True)
class PreparedToolCall:
    spec: ToolSpec
    parameters: BaseModel

    @property
    def arguments(self) -> dict[str, Any]:
        return self.parameters.model_dump(mode="json")


class ToolRuntime:
    """Validates and invokes registered tools without owning feature persistence."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        artifact_writer: ArtifactWriter | None = None,
        policy: ToolPolicy | None = None,
    ) -> None:
        self.registry = registry
        self.artifact_writer = artifact_writer
        if policy is None:
            from .tool_policy import AllowAllPolicy

            policy = AllowAllPolicy()
        self.policy = policy

    def definitions(self, remaining_budget: int | None = None) -> list[dict[str, Any]]:
        return self.registry.definitions(remaining_budget)

    def prepare(self, name: str, arguments: dict[str, Any]) -> PreparedToolCall:
        spec = self.registry.get(name)
        return PreparedToolCall(spec, spec.validate(arguments))

    async def preflight(
        self,
        context: ToolContext,
        calls: list[tuple[str, PreparedToolCall]],
        *,
        approved_rules: frozenset[str] = frozenset(),
        rejected_call_ids: frozenset[str] = frozenset(),
    ) -> dict[str, PolicyEvaluation]:
        from .tool_policy import PolicyEvaluation

        decisions: dict[str, PolicyEvaluation] = {}
        for call_id, prepared in calls:
            if call_id in rejected_call_ids:
                decisions[call_id] = PolicyEvaluation(
                    "deny", "用户拒绝了本次工具调用"
                )
                continue
            evaluated = self.policy.evaluate(context, prepared)
            decision = await evaluated if inspect.isawaitable(evaluated) else evaluated
            if decision.action == "approval" and decision.requests and (
                decision.rule_key in approved_rules
                or all(request.rule_key in approved_rules for request in decision.requests)
            ):
                decision = PolicyEvaluation(
                    "allow",
                    requests=decision.requests,
                    execution_context=decision.execution_context,
                )
            decisions[call_id] = decision
        return decisions

    async def invoke(
        self,
        context: ToolContext,
        prepared: PreparedToolCall,
        *,
        artifact_call_id: str,
    ) -> InvokedTool:
        result = await prepared.spec.handler(context, prepared.parameters)
        if result.terminal and not result.terminal_content.strip():
            raise RuntimeError(f"终止工具 {prepared.spec.name} 未提供最终内容")
        if self.artifact_writer and not result.artifact_path:
            result.artifact_path = self.artifact_writer(
                context.run_id,
                artifact_call_id,
                result.data,
            )
        return InvokedTool(
            prepared.spec.name,
            prepared.spec.display_name,
            prepared.spec.format_parameters(prepared.parameters),
            result,
        )
