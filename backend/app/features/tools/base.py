from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session


class ToolInputError(ValueError):
    """A tool request the model can correct within the current run."""


@dataclass(frozen=True)
class ToolContext:
    run_id: str
    knowledge_base_id: str
    retrieval_folder_ids: list[str]
    model_profile_id: str
    mode: str
    step_id: str | None = None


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
    terminal_content: str = ""
    terminal: bool = False
    context_key: str = ""
    artifact_path: str = ""
    model_usages: list[dict[str, Any]] = field(default_factory=list)


ToolHandler = Callable[[Session, ToolContext, BaseModel], Awaitable[ToolResult]]
FieldFormatter = Callable[[BaseModel], list[DisplayField]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    display_name: str
    description: str
    input_model: type[BaseModel]
    handler: ToolHandler
    format_parameters: FieldFormatter
    parallel_safe: bool = False
    counts_toward_budget: bool = True
    produces_evidence: bool = False
    side_effect: Literal["read", "write", "execute"] = "read"
    cache_scope: Literal["none", "run"] = "none"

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
            raise ToolInputError(f"工具参数无效：{details}") from exc


class ToolRegistry:
    def __init__(self, specs: list[ToolSpec]):
        self._specs = {spec.name: spec for spec in specs}

    def get(self, name: str) -> ToolSpec:
        spec = self._specs.get(name)
        if not spec:
            raise ToolInputError("工具不在当前运行白名单中")
        return spec

    def definitions(self, *, budget_exhausted: bool = False) -> list[dict[str, Any]]:
        return [
            spec.definition()
            for spec in sorted(self._specs.values(), key=lambda item: item.name)
            if (
                not budget_exhausted
                or not spec.counts_toward_budget
                or spec.cache_scope == "run"
            )
        ]

    @property
    def names(self) -> set[str]:
        return set(self._specs)

    @property
    def has_budget_exempt_tools(self) -> bool:
        return any(not spec.counts_toward_budget for spec in self._specs.values())


@dataclass(frozen=True)
class InvokedTool:
    name: str
    display_name: str
    parameters: list[DisplayField]
    result: ToolResult


class ToolInvoker:
    def __init__(self, registry: ToolRegistry):
        self.registry = registry

    async def invoke(
        self,
        session: Session,
        context: ToolContext,
        name: str,
        arguments: dict[str, Any],
    ) -> InvokedTool:
        spec = self.registry.get(name)
        params = spec.validate(arguments)
        result = await spec.handler(session, context, params)
        if result.terminal and not result.terminal_content.strip():
            raise RuntimeError(f"终止工具 {name} 未提供最终内容")
        return InvokedTool(
            name=spec.name,
            display_name=spec.display_name,
            parameters=spec.format_parameters(params),
            result=result,
        )

    async def invoke_many(
        self,
        session_factory: Callable[[], Session],
        context: ToolContext,
        calls: list[tuple[str, dict[str, Any]]],
    ) -> list[InvokedTool]:
        async def invoke_one(name: str, arguments: dict[str, Any]) -> InvokedTool:
            with session_factory() as session:
                return await self.invoke(session, context, name, arguments)

        if all(self.registry.get(name).parallel_safe for name, _arguments in calls):
            return list(
                await asyncio.gather(*(invoke_one(name, arguments) for name, arguments in calls))
            )
        results = []
        for name, arguments in calls:
            results.append(await invoke_one(name, arguments))
        return results
