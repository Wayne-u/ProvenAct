from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.runtime.tools.contracts import ToolResultKind, ToolSpec, ToolStopReason
from app.runtime.tools.errors import ToolErrorCode, ToolFailure
from app.runtime.tools.failures import render_failure_payload
from app.runtime.tools.prepared import PreparedToolCall
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import ToolActivity, ToolObserver


def group_kind(current: ToolResultKind, candidate: ToolResultKind) -> ToolResultKind:
    priorities = {"file_change": 4, "execution": 3, "evidence": 2, "control": 1, "text": 0}
    return candidate if priorities[candidate] > priorities[current] else current


def invalid_stop_detail(
    fingerprint: str,
    prior_round: set[str],
    current_round: set[str],
    truncated: bool,
) -> str:
    current_round.add(fingerprint)
    if fingerprint not in prior_round:
        return ""
    return "repeated_truncated_tool_call" if truncated else "repeated_invalid_tool_call"


def limit_reason(
    state,
    *,
    max_rounds: int,
    max_tool_calls: int,
    budget_tools_available: bool,
) -> ToolStopReason | None:
    if state.tool_calls_used >= max_tool_calls and not budget_tools_available:
        return "budget_exhausted"
    if state.round_index >= max_rounds:
        return "round_limit"
    return None


@dataclass(frozen=True)
class ToolCallPlan:
    raw: dict[str, Any]
    call_id: str
    name: str
    arguments: dict[str, Any]
    failure: ToolFailure | None
    prepared: PreparedToolCall | None

    @property
    def spec(self) -> ToolSpec | None:
        return self.prepared.spec if self.prepared else None

    @property
    def fingerprint_arguments(self) -> dict[str, Any]:
        if self.prepared and not self.failure:
            return self.arguments
        return {
            "invalid_request": (
                {"code": self.failure.code, "message": str(self.failure)}
                if self.failure
                else None
            ),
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


async def keep_required_plans(
    plans: list[ToolCallPlan],
    required_names: frozenset[str],
    observer: ToolObserver,
    *,
    missing_error: str,
    rejected_error: str,
) -> list[ToolCallPlan]:
    required = [
        plan
        for plan in plans
        if plan.prepared and not plan.failure and plan.name in required_names
    ]
    if not required:
        for plan in plans:
            await observer(
                ToolActivity(
                    "failed",
                    plan.call_id,
                    plan.name,
                    plan.arguments,
                    error=str(plan.failure) if plan.failure else missing_error,
                    counts_toward_budget=False,
                )
            )
        raise RuntimeError(missing_error)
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
                error=str(plan.failure) if plan.failure else rejected_error,
                counts_toward_budget=False,
            )
        )
    return required


async def keep_budgeted_plans(
    plans: list[ToolCallPlan],
    remaining_budget: int,
    observer: ToolObserver,
) -> list[ToolCallPlan]:
    allowed = []
    for plan in plans:
        cost = plan.spec.budget_cost if plan.spec else 1
        if cost > remaining_budget:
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
        remaining_budget -= cost
    return allowed


def plan_tool_call(
    call: dict[str, Any],
    runtime: ToolRuntime,
) -> ToolCallPlan:
    call_id = str(call.get("id") or "")
    function = call.get("function") or {}
    name = str(function.get("name") or "")
    if not call_id or not name:
        raise RuntimeError("模型返回了不完整的工具调用")
    failure = None
    try:
        arguments = json.loads(function.get("arguments") or "{}")
        if not isinstance(arguments, dict):
            arguments = {}
            failure = ToolFailure("工具参数必须是 JSON 对象")
    except (json.JSONDecodeError, TypeError):
        arguments = {}
        failure = ToolFailure(
            "工具参数不是有效 JSON；请按当前工具 schema 重新生成完整 JSON 对象"
        )
    prepared = None
    if not failure:
        try:
            prepared = runtime.prepare(name, arguments)
        except ToolFailure as exc:
            failure = exc
    if prepared:
        arguments = prepared.arguments
    return ToolCallPlan(
        call,
        call_id,
        name,
        arguments,
        failure,
        prepared,
    )


def assistant_tool_message(decision: dict[str, Any], plans: list[ToolCallPlan]) -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant",
        "content": decision.get("content") or "",
        "tool_calls": [plan.raw for plan in plans],
    }
    if decision.get("reasoning_content"):
        message["reasoning_content"] = decision["reasoning_content"]
    return message


def epoch_resume_error(
    plans: list[ToolCallPlan],
    pending_paths: list[str],
) -> str:
    if not pending_paths:
        return ""
    allowed = set(pending_paths)
    if plans and all(
        plan.prepared
        and not plan.failure
        and plan.name in {"read_file", "edit_file"}
        and plan.arguments.get("path") in allowed
        for plan in plans
    ):
        return ""
    return (
        "压缩后必须先从 active_files 中尚未处理的路径恢复任务；"
        "本批只允许对以下路径调用 read_file 或 edit_file："
        + "、".join(pending_paths)
    )


async def rejected_tool_group(
    decision: dict[str, Any],
    calls: list[dict[str, Any]],
    runtime: ToolRuntime,
    observer: ToolObserver,
    error: str,
    *,
    error_code: ToolErrorCode = "INVALID_ARGUMENT",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    plans = [plan_tool_call(call, runtime) for call in calls]
    await observe_planned_calls(plans, [], observer)
    assistant = assistant_tool_message(decision, plans)
    results = []
    for plan in plans:
        await observer(
            ToolActivity(
                "failed",
                plan.call_id,
                plan.name,
                plan.arguments,
                error=error,
                error_code=error_code,
                counts_toward_budget=False,
            )
        )
        results.append(
            {
                "role": "tool",
                "tool_call_id": plan.call_id,
                "content": render_failure_payload(
                    ToolFailure(error, code=error_code)
                ),
            }
        )
    return assistant, results


async def deferred_tool_message(
    plan: ToolCallPlan,
    observer: ToolObserver,
) -> dict[str, Any]:
    message = "已因 Skill 上下文屏障延后；Skill 加载后请根据新上下文重新规划"
    await observer(
        ToolActivity(
            "deferred",
            plan.call_id,
            plan.name,
            plan.arguments,
            error=message,
            error_code="SKILL_CONTEXT_BARRIER",
            counts_toward_budget=False,
        )
    )
    return {
        "role": "tool",
        "tool_call_id": plan.call_id,
        "content": json.dumps(
            {
                "status": "deferred",
                "code": "SKILL_CONTEXT_BARRIER",
                "message": message,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    }
