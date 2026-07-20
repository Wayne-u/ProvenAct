from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from app.runtime.tools.contracts import ToolContext, ToolInputError, ToolSpec
from app.runtime.tools.memo import RunToolMemo
from app.runtime.tools.runtime import PreparedToolCall, ToolRuntime
from app.runtime.tools.state import ToolActivity, ToolObserver


_MAX_CONTEXT_ARGUMENT_CHARS = 12_000


@dataclass(frozen=True)
class ToolCallPlan:
    raw: dict[str, Any]
    call_id: str
    name: str
    arguments: dict[str, Any]
    error: str
    prepared: PreparedToolCall | None
    cache_key: str | None
    cached: bool

    @property
    def spec(self) -> ToolSpec | None:
        return self.prepared.spec if self.prepared else None

    @property
    def fingerprint_arguments(self) -> dict[str, Any]:
        if self.prepared and not self.error:
            return self.arguments
        return {
            "invalid_request": self.error,
            "argument_fields": sorted(self.arguments),
        }


async def observe_planned_calls(
    plans: list[ToolCallPlan],
    overflow: list[ToolCallPlan],
    observer: ToolObserver,
) -> None:
    for plan in [*plans, *overflow]:
        await observer(ToolActivity("planned", plan.call_id, plan.name, plan.arguments))
    for plan in overflow:
        await observer(
            ToolActivity(
                "failed",
                plan.call_id,
                plan.name,
                plan.arguments,
                error="本轮工具调用数量超过工作流限制，未执行",
                counts_toward_budget=False,
            )
        )


async def keep_required_first_plans(
    plans: list[ToolCallPlan],
    required_names: frozenset[str],
    observer: ToolObserver,
) -> list[ToolCallPlan]:
    required = [
        plan for plan in plans
        if plan.prepared and not plan.error and plan.name in required_names
    ]
    if not required:
        error = "模型首轮未有效调用要求的知识工具"
        for plan in plans:
            await observer(
                ToolActivity(
                    "failed",
                    plan.call_id,
                    plan.name,
                    plan.arguments,
                    error=plan.error or error,
                    counts_toward_budget=False,
                )
            )
        raise RuntimeError("模型首轮未有效调用要求的工具")
    required_ids = {plan.call_id for plan in required}
    for plan in plans:
        if plan.call_id in required_ids:
            continue
        await observer(
            ToolActivity(
                "failed",
                plan.call_id,
                plan.name,
                plan.arguments,
                error=plan.error or "显式知识范围的首批调用只允许知识工具",
                counts_toward_budget=False,
            )
        )
    return required


async def keep_budgeted_plans(
    plans: list[ToolCallPlan],
    remaining_budget: int,
    contains_mutation: bool,
    observer: ToolObserver,
) -> list[ToolCallPlan]:
    allowed = []
    for plan in plans:
        cost = plan.spec.budget_cost if plan.spec else 1
        cache_available = plan.cached and not contains_mutation
        if not cache_available and cost > remaining_budget:
            await observer(
                ToolActivity(
                    "failed",
                    plan.call_id,
                    plan.name,
                    plan.arguments,
                    error="工具调用因本次运行预算不足而未执行",
                    counts_toward_budget=False,
                )
            )
            continue
        allowed.append(plan)
        if not cache_available:
            remaining_budget -= cost
    return allowed


def plan_tool_call(
    call: dict[str, Any],
    runtime: ToolRuntime,
    context: ToolContext,
    memo: RunToolMemo,
) -> ToolCallPlan:
    call_id = str(call.get("id") or "")
    function = call.get("function") or {}
    name = str(function.get("name") or "")
    if not call_id or not name:
        raise RuntimeError("模型返回了不完整的工具调用")
    error = ""
    try:
        arguments = json.loads(function.get("arguments") or "{}")
        if not isinstance(arguments, dict):
            arguments = {}
            error = "工具参数必须是 JSON 对象"
    except (json.JSONDecodeError, TypeError):
        arguments = {}
        error = "工具参数不是有效 JSON；请按当前工具 schema 重新生成完整 JSON 对象"
    prepared = None
    if not error:
        try:
            prepared = runtime.prepare(name, arguments)
        except ToolInputError as exc:
            error = str(exc)
    cache_key = memo.key(context, prepared.spec, prepared.parameters) if prepared else None
    if prepared:
        arguments = prepared.arguments
    return ToolCallPlan(
        call,
        call_id,
        name,
        arguments,
        error,
        prepared,
        cache_key,
        memo.contains(cache_key, prepared.spec, prepared.parameters) if prepared else False,
    )


def assistant_tool_message(
    decision: dict[str, Any], plans: list[ToolCallPlan]
) -> dict[str, Any]:
    calls = []
    for plan in plans:
        call = dict(plan.raw)
        function = dict(call.get("function") or {})
        raw_arguments = function.get("arguments")
        arguments = raw_arguments if isinstance(raw_arguments, str) else "{}"
        if len(arguments) > _MAX_CONTEXT_ARGUMENT_CHARS:
            function["arguments"] = json.dumps(
                {
                    "context_projection": "validated arguments omitted",
                    "original_chars": len(arguments),
                    "sha256": hashlib.sha256(arguments.encode("utf-8")).hexdigest(),
                },
                separators=(",", ":"),
            )
        call["function"] = function
        calls.append(call)
    message: dict[str, Any] = {
        "role": "assistant",
        "content": decision.get("content") or "",
        "tool_calls": calls,
    }
    if decision.get("reasoning_content"):
        message["reasoning_content"] = decision["reasoning_content"]
    return message
