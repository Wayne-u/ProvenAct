from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.runtime import PreparedToolCall
from app.runtime.tools.policy import PolicyEvaluation


def fake_spec(
    *,
    budget_cost: int = 1,
    result_kind: str = "text",
    effect: str = "read_only",
    cache_scope: str = "none",
    concurrency: str = "parallel",
):
    return type(
        "Spec",
        (),
        {
            "budget_cost": budget_cost,
            "result_kind": result_kind,
            "effect": effect,
            "cache_scope": cache_scope,
            "cache_resolver": None,
            "cache_aggregator": None,
            "exclusive_round": False,
            "concurrency": concurrency,
        },
    )()


class FakeRuntime:
    def __init__(self, invoker):
        self.invoker = invoker
        self.registry = invoker.registry

    def definitions(self, remaining_budget=None, allowed_names=None):
        definitions = self.registry.definitions(remaining_budget=remaining_budget)
        if allowed_names is None:
            return definitions
        return [
            definition
            for definition in definitions
            if definition["function"]["name"] in allowed_names
        ]

    def prepare(self, name, arguments):
        spec = self.registry.get(name)
        if not hasattr(spec, "name"):
            spec.name = name
        return PreparedToolCall(spec, FakeParameters.model_validate(arguments))

    async def preflight(self, _context, calls, **_kwargs):
        return {call_id: PolicyEvaluation("allow") for call_id, _prepared in calls}

    async def guard_calls(self, _context, calls, **_kwargs):
        return {call_id: PolicyEvaluation("allow") for call_id, *_rest in calls}

    async def invoke(
        self,
        context,
        prepared,
        *,
        artifact_call_id,
        progress_observer=None,
        progress_call_id=None,
        preflight_context=None,
    ):
        del artifact_call_id
        del progress_observer
        del progress_call_id
        del preflight_context
        return (
            await self.invoker.invoke_many(
                None,
                context,
                [(prepared.spec.name, prepared.arguments)],
            )
        )[0]


def tool_context() -> ToolContext:
    return ToolContext("test-run")


class FakeParameters(BaseModel):
    model_config = ConfigDict(extra="allow")
