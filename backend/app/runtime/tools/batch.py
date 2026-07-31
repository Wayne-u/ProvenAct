from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.execution_profile import (
    ToolExecutionProfile,
    profiles_compatible,
)
from app.runtime.tools.planning import ToolCallPlan
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.scheduler import InvocationOutcome, ScheduledCall, invoke_calls
from app.runtime.tools.state import ToolObserver


async def execute_ready_batch(
    allowed: list[ToolCallPlan],
    start: int,
    *,
    runtime: ToolRuntime,
    context: ToolContext,
    resource_versions: dict[str, str],
    visible_context_keys: frozenset[str],
    policy_decisions: dict[str, Any],
    max_parallel: int,
    observer: ToolObserver,
) -> dict[str, InvocationOutcome]:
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

    scheduled: list[ScheduledCall] = []
    for candidate in group:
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
        replace(
            context,
            resource_versions=dict(resource_versions),
            visible_context_keys=visible_context_keys,
        ),
        scheduled,
        max_parallel=max_parallel if first_profile.batchable else 1,
        observer=observer,
    )
    return {
        call.call_id: outcome
        for call, outcome in zip(scheduled, invoked, strict=True)
    }
