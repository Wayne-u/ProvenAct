from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.execution_profile import (
    ToolExecutionProfile,
    profiles_compatible,
)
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
    first_decision = policy_decisions.get(first.call_id)
    first_profile = first.spec.resolve_execution(
        first.prepared.parameters,
        first_decision.execution_context if first_decision else None,
    )
    group = [first]
    profiles: dict[str, ToolExecutionProfile] = {first.call_id: first_profile}
    if first_profile.batchable:
        group = []
        for candidate in allowed[start:]:
            decision = policy_decisions.get(candidate.call_id)
            if (
                candidate.failure
                or not candidate.prepared
                or (decision and decision.action == "deny")
            ):
                break
            profile = candidate.spec.resolve_execution(
                candidate.prepared.parameters,
                decision.execution_context if decision else None,
            )
            if any(
                not profiles_compatible(profile, profiles[item.call_id])
                for item in group
            ):
                break
            profiles[candidate.call_id] = profile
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
                profiles[candidate.call_id],
            )
        )

    invoked = await invoke_calls(
        runtime,
        replace(context, resource_versions=dict(resource_versions)),
        scheduled,
        max_parallel=max_parallel if first_profile.batchable else 1,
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
