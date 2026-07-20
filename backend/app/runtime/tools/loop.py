from __future__ import annotations

import json
from typing import Any, Literal

from app.ingestion.chunking import token_count
from app.runtime.context import stable_prefix_hash
from app.runtime.internal_protocol import contains_internal_tool_protocol
from app.runtime.tools.artifacts import render_tool_payload
from app.runtime.tools.planning import (
    assistant_tool_message,
    keep_budgeted_plans,
    keep_required_first_plans,
    observe_planned_calls,
    plan_tool_call,
)
from app.runtime.tools.citations import citation_key, merge_citations
from app.runtime.tools.context import ToolContextBuffer
from app.runtime.tools.contracts import (
    ToolContext,
    ToolDecisionClient,
    ToolInputError,
    ToolResultKind,
    ToolStopReason,
)
from app.runtime.tools.memo import RunToolMemo
from app.runtime.tools.failures import render_failure_payload
from app.runtime.tools.policy import (
    advance_call_sequence,
    canonical_call_fingerprint,
    merge_policy_evaluations,
)
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import (
    AfterTool,
    NarrativeObserver,
    PendingPreflight,
    StateObserver,
    ToolActivity,
    ToolLoopOutcome,
    ToolLoopState,
    ToolObserver,
    observe_finished_durably,
)
from app.runtime.usage import add_model_usage
ToolPolicy = Literal["disabled", "auto", "required"]


def _build_buffer(
    state: ToolLoopState,
    *,
    max_context_tokens: int,
    max_tool_result_tokens: int,
) -> ToolContextBuffer:
    buffer = ToolContextBuffer(
        state.initial_messages,
        max_context_tokens=max_context_tokens,
        max_tool_tokens=max_tool_result_tokens,
    )
    for group in state.groups:
        buffer.add_group(
            group["assistant"],
            group["results"],
            context_keys=set(group.get("context_keys") or []),
            kind=group["kind"],
        )
    return buffer


def _group_kind(current: ToolResultKind, candidate: ToolResultKind) -> ToolResultKind:
    priorities = {"file_change": 4, "execution": 3, "evidence": 2, "control": 1, "text": 0}
    return candidate if priorities[candidate] > priorities[current] else current


def _outcome(
    state: ToolLoopState,
    buffer: ToolContextBuffer,
    *,
    content: str = "",
    finish_reason: str = "",
    stop_reason: ToolStopReason,
    stop_detail: str = "",
    terminated_by_tool: str = "",
) -> ToolLoopOutcome:
    state.citations = merge_citations(state.citations)
    return ToolLoopOutcome(
        state,
        content,
        buffer.messages,
        finish_reason,
        terminated_by_tool,
        stop_reason,
        stop_detail,
        buffer.tool_tokens,
    )


def _limit_reason(
    state: ToolLoopState,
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


def _decision_messages(
    buffer: ToolContextBuffer,
    *,
    limit_reason: ToolStopReason | None,
) -> list[dict[str, Any]]:
    if not limit_reason:
        return buffer.messages
    instruction = (
        "工具阶段已结束。只能根据已有上下文直接给出最终回答；"
        "不得请求、描述或输出任何工具调用协议。"
    )
    return [*buffer.messages, {"role": "system", "content": instruction}]


async def run_tool_loop(
    client: ToolDecisionClient,
    state: ToolLoopState,
    runtime: ToolRuntime,
    context: ToolContext,
    *,
    max_rounds: int,
    max_tool_calls: int,
    max_output_tokens: int,
    max_tool_result_tokens: int,
    max_context_tokens: int,
    thinking_effort: str,
    observer: ToolObserver,
    narrative: NarrativeObserver | None = None,
    tool_choice: str = "auto",
    tool_policy: ToolPolicy = "auto",
    required_first_tool_names: frozenset[str] = frozenset(),
    max_calls_per_round: int | None = None,
    max_single_tool_result_tokens: int | None = None,
    after_tool: AfterTool | None = None,
    state_observer: StateObserver | None = None,
    approved_call_ids: frozenset[str] = frozenset(),
    rejected_call_ids: frozenset[str] = frozenset(),
) -> ToolLoopOutcome:
    buffer = _build_buffer(
        state,
        max_context_tokens=max_context_tokens,
        max_tool_result_tokens=max_tool_result_tokens,
    )
    if state_observer and state.groups:
        await state_observer(state, buffer.tool_tokens)
        buffer = _build_buffer(
            state,
            max_context_tokens=max_context_tokens,
            max_tool_result_tokens=max_tool_result_tokens,
        )
    buffer.ensure_within_limits()
    memo = RunToolMemo()
    finish_reason = ""

    while True:
        usage: dict[str, Any] = {}
        remaining_budget = max(0, max_tool_calls - state.tool_calls_used)
        limit_reason = _limit_reason(
            state,
            max_rounds=max_rounds,
            max_tool_calls=max_tool_calls,
            budget_tools_available=(
                tool_policy == "required"
                and runtime.registry.has_budget_exempt_tools
            ),
        )
        definitions = [] if limit_reason else runtime.definitions()
        if state.round_index == 0 and required_first_tool_names:
            definitions = [
                definition
                for definition in definitions
                if definition["function"]["name"] in required_first_tool_names
            ]
        if tool_policy == "disabled" and definitions:
            raise RuntimeError("禁用工具的运行不应包含工具定义")
        current_choice = (
            "required" if tool_policy == "required" and state.round_index == 0 else tool_choice
        )
        resuming_pending_batch = bool(state.pending_calls)
        if resuming_pending_batch:
            decision = state.pending_assistant or {"role": "assistant", "content": ""}
            calls = state.pending_calls
            finish_reason = state.pending_finish_reason
        else:
            decision_messages = _decision_messages(
                buffer,
                limit_reason=limit_reason,
            )
            decision, usage = await client.tool_decision_with_usage(
                decision_messages,
                definitions,
                thinking_effort=thinking_effort,
                tool_choice=current_choice,
                max_tokens=max_output_tokens,
            )
            add_model_usage(state, usage)
            state.call_usages.append(
                {
                    **usage,
                    "purpose": "tool_decision",
                    "prefix_hash": stable_prefix_hash(decision_messages, definitions),
                }
            )
            finish_reason = usage.get("finish_reason", "")
            calls = decision.get("tool_calls") or []
        if tool_policy == "disabled" and calls:
            raise RuntimeError("模型调用了本轮未提供的工具")
        if not calls:
            if not limit_reason and tool_policy == "required" and state.round_index == 0:
                raise RuntimeError("模型未按要求在首轮调用工具")
            content = (decision.get("content") or "").strip()
            if limit_reason and contains_internal_tool_protocol(content):
                return _outcome(
                    state,
                    buffer,
                    finish_reason=finish_reason,
                    stop_reason=limit_reason,
                    stop_detail="final_answer_requested_tool",
                )
            if not content:
                if finish_reason == "length":
                    output_tokens = max(0, int(usage.get("output_tokens", 0) or 0))
                    reasoning_tokens = max(
                        0, int(usage.get("reasoning_tokens", 0) or 0)
                    )
                    raise RuntimeError(
                        "模型推理达到输出上限，未生成正文或工具调用"
                        f"（output_tokens={output_tokens}，"
                        f"reasoning_tokens={reasoning_tokens}）"
                    )
                raise RuntimeError("模型既未调用工具，也未返回正文")
            return _outcome(
                state,
                buffer,
                content=content,
                finish_reason=finish_reason,
                stop_reason="completed",
            )

        if limit_reason:
            return _outcome(
                state,
                buffer,
                finish_reason=finish_reason,
                stop_reason=limit_reason,
                stop_detail="final_answer_requested_tool",
            )

        overflow_calls = []
        if max_calls_per_round is not None:
            overflow_calls = calls[max_calls_per_round:]
            calls = calls[:max_calls_per_round]
        plans = [plan_tool_call(call, runtime, context, memo) for call in calls]
        overflow_plans = [
            plan_tool_call(call, runtime, context, memo) for call in overflow_calls
        ]
        if narrative is not None and not resuming_pending_batch:
            narrative_text = (decision.get("content") or "").strip()
            if narrative_text:
                await narrative(narrative_text)
        if not resuming_pending_batch:
            await observe_planned_calls(plans, overflow_plans, observer)
        if state.round_index == 0 and required_first_tool_names:
            plans = await keep_required_first_plans(
                plans, required_first_tool_names, observer
            )
        contains_mutation = any(
            plan.spec and plan.spec.effect == "mutating" for plan in plans
        )
        allowed = await keep_budgeted_plans(
            plans, remaining_budget, contains_mutation, observer
        )
        if not allowed:
            return _outcome(
                state,
                buffer,
                finish_reason=finish_reason,
                stop_reason="budget_exhausted",
            )

        assistant_message = assistant_tool_message(decision, allowed)
        fingerprints = {
            plan.call_id: canonical_call_fingerprint(
                plan.name,
                plan.fingerprint_arguments,
            )
            for plan in allowed
        }
        if resuming_pending_batch:
            missing_occurrences = {
                plan.call_id for plan in allowed
                if plan.call_id not in state.pending_occurrences
            }
            if missing_occurrences:
                raise RuntimeError("审批检查点缺少调用计数")
            occurrences = dict(state.pending_occurrences)
        else:
            occurrences, state.recent_call_fingerprint, state.recent_call_count = (
                advance_call_sequence(
                    fingerprints,
                    state.recent_call_fingerprint,
                    state.recent_call_count,
                )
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
                for plan in allowed
                if plan.prepared and not plan.error
            ],
            approved_call_ids=approved_call_ids,
            rejected_call_ids=rejected_call_ids,
            expected_contexts=(
                state.preflight_contexts("guard") if resuming_pending_batch else None
            ),
        )
        tool_policy_decisions = await runtime.preflight(
            context,
            [
                (plan.call_id, plan.prepared)
                for plan in allowed
                if plan.prepared and not plan.error
            ],
            approved_call_ids=approved_call_ids,
            rejected_call_ids=rejected_call_ids,
            expected_contexts=(
                state.preflight_contexts("tool") if resuming_pending_batch else None
            ),
        )
        policy_decisions = {}
        for plan_index, plan in enumerate(allowed):
            evaluations = [
                decisions[plan.call_id]
                for decisions in (guard_decisions, tool_policy_decisions)
                if plan.call_id in decisions
            ]
            if evaluations:
                policy_decisions[plan.call_id] = merge_policy_evaluations(*evaluations)
        approvals = [
            {
                "call_id": plan.call_id,
                "tool_name": plan.name,
                **policy_decisions[plan.call_id].to_dict(),
            }
            for plan in allowed
            if plan.call_id in policy_decisions
            and policy_decisions[plan.call_id].action == "approval"
        ]
        if approvals:
            state.pending_assistant = assistant_message
            state.pending_calls = [plan.raw for plan in allowed]
            state.pending_approvals = approvals
            state.pending_occurrences = occurrences
            state.pending_preflights = {
                call_id: PendingPreflight(
                    guard=guard_decisions[call_id].to_dict(),
                    tool=tool_policy_decisions[call_id].to_dict(),
                )
                for call_id in policy_decisions
            }
            state.pending_finish_reason = finish_reason
            return _outcome(
                state,
                buffer,
                finish_reason=finish_reason,
                stop_reason="approval_required",
            )
        state.pending_assistant = None
        state.pending_calls = []
        state.pending_approvals = []
        state.pending_occurrences = {}
        state.pending_preflights = {}
        state.pending_finish_reason = ""
        tool_messages: list[dict[str, Any]] = []
        context_keys: set[str] = set()
        kind: ToolResultKind = "text"
        terminal_content = ""
        terminal_tool = ""
        policy_detail = ""

        for plan in allowed:
            cost = plan.spec.budget_cost if plan.spec else 1
            policy_decision = policy_decisions.get(plan.call_id)
            if policy_decision and policy_decision.action == "deny":
                error = policy_decision.reason or "工具策略拒绝了本次调用"
                await observer(
                    ToolActivity("failed", plan.call_id, plan.name, plan.arguments, error=error)
                )
                tool_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": plan.call_id,
                        "content": render_failure_payload(error, status="denied"),
                    }
                )
                state.tool_calls_used += cost
                continue
            if plan.error or not plan.prepared:
                error = plan.error
                truncated = finish_reason == "length"
                if truncated:
                    error = (
                        "模型输出达到上限，工具参数被截断；请将实现拆成更小文件或调用，"
                        "下一轮重新生成完整 JSON"
                    )
                await observer(
                    ToolActivity("failed", plan.call_id, plan.name, plan.arguments, error=error)
                )
                tool_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": plan.call_id,
                        "content": render_failure_payload(error),
                    }
                )
                state.tool_calls_used += cost
                if occurrences[plan.call_id] >= 2:
                    policy_detail = (
                        "repeated_truncated_tool_call"
                        if truncated
                        else "repeated_invalid_tool_call"
                    )
                continue

            await observer(ToolActivity("started", plan.call_id, plan.name, plan.arguments))
            invoked = memo.get(plan.cache_key, plan.spec, plan.prepared.parameters)
            cache_hit = invoked is not None
            if not cache_hit:
                state.tool_calls_used += cost
                try:
                    artifact_id = (
                        plan.call_id
                    )
                    invoked = await runtime.invoke(
                        context,
                        plan.prepared,
                        artifact_call_id=artifact_id,
                        progress_observer=observer,
                        progress_call_id=plan.call_id,
                        preflight_context=(
                            policy_decision.execution_context
                            if policy_decision
                            else None
                        ),
                    )
                except ToolInputError as exc:
                    error = str(exc)
                    await observer(
                        ToolActivity(
                            "failed", plan.call_id, plan.name, plan.arguments, error=error
                        )
                    )
                    tool_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": plan.call_id,
                            "content": render_failure_payload(error),
                        }
                    )
                    continue
                except Exception as exc:
                    await observer(
                        ToolActivity(
                            "failed", plan.call_id, plan.name, plan.arguments, error=str(exc)
                        )
                    )
                    raise
                for model_usage in invoked.result.model_usages:
                    add_model_usage(state, model_usage)
                memo.invalidate_after(plan.spec, invoked.result.workspace_changes)
                memo.store(plan.cache_key, plan.spec, plan.prepared.parameters, invoked)
            if invoked is None:
                raise RuntimeError("工具运行时未返回结果")

            for citation in invoked.result.citations:
                key = citation_key(citation)
                if key not in state.evidence_ids:
                    state.evidence_ids[key] = f"E{len(state.evidence_ids) + 1}"
                citation["evidence_id"] = state.evidence_ids[key]
            state.citations.extend(invoked.result.citations)
            if invoked.result.context_key:
                context_keys.add(invoked.result.context_key)
            kind = _group_kind(kind, plan.spec.result_kind)
            if after_tool:
                policy_detail = policy_detail or (after_tool(invoked, state) or "")
            await observe_finished_durably(
                observer,
                ToolActivity(
                    "finished",
                    plan.call_id,
                    plan.name,
                    plan.arguments,
                    invoked=invoked,
                    cached=cache_hit,
                ),
            )
            pending_tokens = sum(
                token_count(str(message.get("content") or "")) for message in tool_messages
            )
            assistant_tokens = token_count(
                json.dumps(assistant_message, ensure_ascii=False, separators=(",", ":"))
            )
            if max_single_tool_result_tokens is None:
                remaining_tokens = max(
                    0,
                    max_tool_result_tokens
                    - buffer.tool_tokens
                    - assistant_tokens
                    - pending_tokens,
                )
                remaining_slots = max(1, max_tool_calls - state.tool_calls_used + 1)
            else:
                remaining_tokens = max(
                    0,
                    max_tool_result_tokens
                    - buffer.tool_tokens
                    - assistant_tokens
                    - pending_tokens,
                )
                remaining_slots = max(1, len(allowed) - plan_index)
            result_tokens = remaining_tokens // remaining_slots
            if max_single_tool_result_tokens is not None:
                result_tokens = min(result_tokens, max_single_tool_result_tokens)
            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": plan.call_id,
                    "content": render_tool_payload(
                        invoked.result.visible_payload(),
                        summary=invoked.result.summary,
                        artifact_path=invoked.result.artifact_path,
                        max_tokens=result_tokens,
                    ),
                }
            )
            if invoked.result.terminal:
                terminal_content = invoked.result.terminal_content
                terminal_tool = invoked.name

        buffer.add_group(
            assistant_message,
            tool_messages,
            context_keys=context_keys,
            kind=kind,
        )
        state.group_seq += 1
        state.groups.append({
            "seq": state.group_seq,
            "assistant": assistant_message,
            "results": tool_messages,
            "context_keys": sorted(context_keys),
            "kind": kind,
        })
        if state_observer:
            await state_observer(state, buffer.tool_tokens)
            buffer = _build_buffer(
                state,
                max_context_tokens=max_context_tokens,
                max_tool_result_tokens=max_tool_result_tokens,
            )
        buffer.ensure_within_limits()
        state.round_index += 1
        if terminal_content:
            return _outcome(
                state,
                buffer,
                content=terminal_content,
                finish_reason=finish_reason,
                stop_reason="terminal_tool",
                terminated_by_tool=terminal_tool,
            )
        if policy_detail:
            return _outcome(
                state,
                buffer,
                finish_reason=finish_reason,
                stop_reason="policy_stop",
                stop_detail=policy_detail,
            )
