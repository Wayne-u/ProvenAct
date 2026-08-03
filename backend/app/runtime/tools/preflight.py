from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .contracts import ToolContext
from .planning import ToolCallPlan
from .policy import (
    PolicyEvaluation,
    advance_call_counts,
    canonical_call_fingerprint,
    merge_policy_evaluations,
)
from .runtime import ToolRuntime
from .state import ToolLoopState


@dataclass(frozen=True)
class PreflightBatch:
    fingerprints: dict[str, str]
    occurrences: dict[str, int]
    decisions: dict[str, PolicyEvaluation]
    guard_decisions: dict[str, PolicyEvaluation]
    tool_decisions: dict[str, PolicyEvaluation]
    approvals: list[dict[str, Any]]


async def evaluate_preflight_batch(
    runtime: ToolRuntime,
    context: ToolContext,
    plans: list[ToolCallPlan],
    state: ToolLoopState,
    *,
    resuming: bool,
    approved_call_ids: frozenset[str],
    rejected_call_ids: frozenset[str],
) -> PreflightBatch:
    fingerprints = {
        plan.call_id: canonical_call_fingerprint(
            plan.name,
            plan.fingerprint_arguments,
        )
        for plan in plans
    }
    if resuming:
        missing = {
            plan.call_id for plan in plans if plan.call_id not in state.pending_occurrences
        }
        if missing:
            raise RuntimeError("审批检查点缺少调用计数")
        occurrences = dict(state.pending_occurrences)
    else:
        occurrences, state.call_fingerprint_counts = advance_call_counts(
            [
                (
                    plan.call_id,
                    fingerprints[plan.call_id],
                    bool(plan.spec and plan.spec.declared_effect == "mutating"),
                )
                for plan in plans
            ],
            state.call_fingerprint_counts,
        )

    guard_decisions = await runtime.guard_calls(
        context,
        [
            (
                plan.call_id,
                plan.name,
                plan.arguments,
                fingerprints[plan.call_id],
                occurrences[plan.call_id],
            )
            for plan in plans
            if plan.prepared and not plan.failure
        ],
        approved_call_ids=approved_call_ids,
        rejected_call_ids=rejected_call_ids,
        expected_contexts=state.preflight_contexts("guard") if resuming else None,
    )
    tool_decisions = await runtime.preflight(
        context,
        [
            (plan.call_id, plan.prepared)
            for plan in plans
            if plan.prepared and not plan.failure
        ],
        approved_call_ids=approved_call_ids,
        rejected_call_ids=rejected_call_ids,
        expected_contexts=state.preflight_contexts("tool") if resuming else None,
    )
    decisions = {}
    for plan in plans:
        evaluations = [
            source[plan.call_id]
            for source in (guard_decisions, tool_decisions)
            if plan.call_id in source
        ]
        if evaluations:
            decisions[plan.call_id] = merge_policy_evaluations(*evaluations)
    approvals = [
        {
            "call_id": plan.call_id,
            "tool_name": plan.name,
            **decisions[plan.call_id].to_dict(),
        }
        for plan in plans
        if plan.call_id in decisions and decisions[plan.call_id].action == "approval"
    ]
    return PreflightBatch(
        fingerprints,
        occurrences,
        decisions,
        guard_decisions,
        tool_decisions,
        approvals,
    )
