from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .tool_contracts import InvokedTool, ToolContext, ToolRegistry, ToolSpec


ArtifactWriter = Callable[[str, str, dict[str, Any]], str]


@dataclass(frozen=True)
class PreparedToolCall:
    spec: ToolSpec
    arguments: dict[str, Any]


class ToolRuntime:
    """Validates and invokes registered tools without owning feature persistence."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        artifact_writer: ArtifactWriter | None = None,
    ) -> None:
        self.registry = registry
        self.artifact_writer = artifact_writer

    def definitions(self, remaining_budget: int | None = None) -> list[dict[str, Any]]:
        return self.registry.definitions(remaining_budget)

    def prepare(self, name: str, arguments: dict[str, Any]) -> PreparedToolCall:
        spec = self.registry.get(name)
        spec.validate(arguments)
        return PreparedToolCall(spec, arguments)

    async def invoke(
        self,
        context: ToolContext,
        prepared: PreparedToolCall,
        *,
        artifact_call_id: str,
    ) -> InvokedTool:
        params = prepared.spec.validate(prepared.arguments)
        result = await prepared.spec.handler(context, params)
        if result.terminal and not result.terminal_content.strip():
            raise RuntimeError(f"终止工具 {prepared.spec.name} 未提供最终内容")
        if self.artifact_writer and not result.artifact_path:
            result.artifact_path = self.artifact_writer(
                context.run_id,
                artifact_call_id,
                result.visible_payload(),
            )
        return InvokedTool(
            prepared.spec.name,
            prepared.spec.display_name,
            prepared.spec.format_parameters(params),
            result,
        )
