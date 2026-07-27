from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.memo import RunToolMemo
from app.runtime.tools.planning import ToolCallPlan
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.scheduler import InvocationOutcome, ScheduledCall, invoke_calls
from app.runtime.tools.state import ToolActivity, ToolObserver


@dataclass(frozen=True)
class BatchInvocation:
    outcome: InvocationOutcome
    cache_hit: bool
    cached_epoch: int | None


async def execute_ready_batch(
    allowed: list[ToolCallPlan],
    start: int,
    *,
    runtime: ToolRuntime,
    context: ToolContext,
    resource_versions: dict[str, str],
    memo: RunToolMemo,
    policy_decisions: dict[str, Any],
    max_parallel: int,
    observer: ToolObserver,
) -> dict[str, BatchInvocation]:
    first = allowed[start]
    group = [first]
    if first.spec.concurrency == "parallel":
        group = []
        for candidate in allowed[start:]:
            decision = policy_decisions.get(candidate.call_id)
            if (
                candidate.failure
                or not candidate.prepared
                or candidate.spec.concurrency != "parallel"
                or (decision and decision.action == "deny")
            ):
                break
            group.append(candidate)

    completed: dict[str, BatchInvocation] = {}
    scheduled: list[ScheduledCall] = []
    cache_state: dict[str, tuple[bool, int | None]] = {}
    for candidate in group:
        cached_epoch = memo.context_epoch(candidate.cache_key)
        cached = memo.get(
            candidate.cache_key,
            candidate.spec,
            candidate.prepared.parameters,
        )
        cache_state[candidate.call_id] = cached is not None, cached_epoch
        if cached is not None:
            await observer(
                ToolActivity(
                    "started",
                    candidate.call_id,
                    candidate.name,
                    candidate.arguments,
                )
            )
            completed[candidate.call_id] = BatchInvocation(
                InvocationOutcome(invoked=cached),
                True,
                cached_epoch,
            )
            continue
        decision = policy_decisions.get(candidate.call_id)
        scheduled.append(
            ScheduledCall(
                candidate.call_id,
                candidate.name,
                candidate.arguments,
                candidate.prepared,
                decision.execution_context if decision else None,
            )
        )

    invoked = await invoke_calls(
        runtime,
        replace(context, resource_versions=dict(resource_versions)),
        scheduled,
        max_parallel=max_parallel if first.spec.concurrency == "parallel" else 1,
        observer=observer,
    )
    for call, outcome in zip(scheduled, invoked, strict=True):
        cache_hit, cached_epoch = cache_state[call.call_id]
        completed[call.call_id] = BatchInvocation(
            outcome,
            cache_hit,
            cached_epoch,
        )
    return completed
