from __future__ import annotations

import json
from typing import Any

from app.ingestion.chunking import token_count
from app.runtime.context import stable_prefix_hash
from app.runtime.internal_protocol import contains_internal_tool_protocol
from app.runtime.tools.artifacts import render_tool_payload
from app.runtime.tools.audit import tool_execution_id
from app.runtime.tools.planning import (
    assistant_tool_message,
    decision_messages as build_decision_messages,
    group_kind,
    invalid_stop_detail,
    keep_budgeted_plans,
    keep_required_plans,
    limit_reason,
    observe_planned_calls,
    plan_tool_call,
    rejected_tool_group,
)
from app.runtime.tools.citations import citation_key
from app.runtime.tools.context import (
    build_context_buffer,
    state_context_capacity,
)
from app.runtime.tools.contracts import (
    ToolContext,
    ToolDecisionClient,
    ToolInputError,
    ToolResultKind,
)
from app.runtime.tools.memo import RunToolMemo
from app.runtime.tools.failures import render_failure_payload
from app.runtime.tools.groups import append_group
from app.runtime.tools.outcome import ToolPolicy, tool_loop_outcome as _outcome
from app.runtime.tools.transitions import apply_after_tool
from app.runtime.tools.policy import (
    advance_call_counts,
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
    buffer = build_context_buffer(
        state,
        max_context_tokens=state_context_capacity(state, max_context_tokens),
        max_tool_tokens=max_tool_result_tokens,
    )
    if state_observer and state.groups:
        await state_observer(state, buffer.tool_tokens)
        buffer = build_context_buffer(
            state,
            max_context_tokens=state_context_capacity(state, max_context_tokens),
            max_tool_tokens=max_tool_result_tokens,
        )
    buffer.ensure_within_limits()
    memo = RunToolMemo()
    finish_reason = ""
    finalization_corrected = False
    while True:
        usage: dict[str, Any] = {}
        resuming_pending_batch = bool(state.pending_calls)
        remaining_budget = max(0, max_tool_calls - state.tool_calls_used)
        current_limit = limit_reason(
            state,
            max_rounds=max_rounds,
            max_tool_calls=max_tool_calls,
            budget_tools_available=(
                tool_policy == "required" and runtime.registry.has_budget_exempt_tools
            ),
        )
        definitions = (
            []
            if current_limit
            else runtime.definitions(
                allowed_names=(
                    set(state.tool_allowlist)
                    if state.tool_allowlist is not None
                    else None
                )
            )
        )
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
        if resuming_pending_batch:
            decision = state.pending_assistant or {"role": "assistant", "content": ""}
            calls = state.pending_calls
            finish_reason = state.pending_finish_reason
        else:
            request_messages = build_decision_messages(
                buffer.messages,
                current_limit=current_limit,
                corrected=finalization_corrected,
            )
            decision, usage = await client.tool_decision_with_usage(
                request_messages,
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
                    "prefix_hash": stable_prefix_hash(request_messages, definitions),
                }
            )
            finish_reason = usage.get("finish_reason", "")
            calls = decision.get("tool_calls") or []
        if tool_policy == "disabled" and calls:
            raise RuntimeError("模型调用了本轮未提供的工具")
        if not calls:
            if not current_limit and tool_policy == "required" and state.round_index == 0:
                raise RuntimeError("模型未按要求在首轮调用工具")
            content = (decision.get("content") or "").strip()
            if current_limit and contains_internal_tool_protocol(content):
                return _outcome(
                    state,
                    buffer,
                    finish_reason=finish_reason,
                    stop_reason=current_limit,
                    stop_detail="final_answer_requested_tool",
                )
            if not content:
                if finish_reason == "length":
                    output_tokens = max(0, int(usage.get("output_tokens", 0) or 0))
                    reasoning_tokens = max(0, int(usage.get("reasoning_tokens", 0) or 0))
                    return _outcome(
                        state,
                        buffer,
                        finish_reason=finish_reason,
                        stop_reason="output_exhausted",
                        stop_detail=(
                            "reasoning_only"
                            f":output_tokens={output_tokens}"
                            f":reasoning_tokens={reasoning_tokens}"
                        ),
                    )
                raise RuntimeError("模型既未调用工具，也未返回正文")
            return _outcome(
                state,
                buffer,
                content=content,
                finish_reason=finish_reason,
                stop_reason="completed",
            )

        if current_limit:
            error = "工具阶段已结束，本次工具请求未执行；请只返回纯文本里程碑总结"
            assistant, results = await rejected_tool_group(
                decision,
                calls,
                runtime,
                context,
                memo,
                observer,
                error,
            )
            append_group(
                state, buffer, assistant, results, context_keys=set(), kind="text"
            )
            if state_observer:
                await state_observer(state, buffer.tool_tokens)
                buffer = build_context_buffer(
                    state,
                    max_context_tokens=state_context_capacity(state, max_context_tokens),
                    max_tool_tokens=max_tool_result_tokens,
                )
            buffer.ensure_within_limits()
            if finalization_corrected:
                return _outcome(
                    state,
                    buffer,
                    finish_reason=finish_reason,
                    stop_reason=current_limit,
                    stop_detail="final_answer_requested_tool",
                )
            finalization_corrected = True
            continue

        overflow_calls = []
        if max_calls_per_round is not None:
            overflow_calls = calls[max_calls_per_round:]
            calls = calls[:max_calls_per_round]
        plans = [plan_tool_call(call, runtime, context, memo) for call in calls]
        overflow_plans = [plan_tool_call(call, runtime, context, memo) for call in overflow_calls]
        exclusive = [plan for plan in plans if plan.spec and plan.spec.exclusive_round]
        if exclusive and len(plans) != 1:
            assistant, results = await rejected_tool_group(
                decision,
                calls,
                runtime,
                context,
                memo,
                observer,
                "该控制工具必须单独调用，请在下一批只调用它",
            )
            append_group(
                state, buffer, assistant, results, context_keys=set(), kind="control"
            )
            if state_observer:
                await state_observer(state, buffer.tool_tokens)
                buffer = build_context_buffer(
                    state,
                    max_context_tokens=state_context_capacity(state, max_context_tokens),
                    max_tool_tokens=max_tool_result_tokens,
                )
            buffer.ensure_within_limits()
            continue
        if narrative is not None and not resuming_pending_batch:
            narrative_text = (decision.get("content") or "").strip()
            if narrative_text:
                await narrative(narrative_text)
        if not resuming_pending_batch:
            await observe_planned_calls(plans, overflow_plans, observer)
        if state.round_index == 0 and required_first_tool_names:
            plans = await keep_required_plans(
                plans,
                required_first_tool_names,
                observer,
                missing_error="模型首轮未有效调用要求的工具",
                rejected_error="显式知识范围的首批调用只允许知识工具",
            )
        contains_mutation = any(plan.spec and plan.spec.effect == "mutating" for plan in plans)
        allowed = await keep_budgeted_plans(plans, remaining_budget, contains_mutation, observer)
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
                plan.call_id for plan in allowed if plan.call_id not in state.pending_occurrences
            }
            if missing_occurrences:
                raise RuntimeError("审批检查点缺少调用计数")
            occurrences = dict(state.pending_occurrences)
        else:
            occurrences, state.call_fingerprint_counts = advance_call_counts(
                [
                    (
                        plan.call_id,
                        fingerprints[plan.call_id],
                        bool(plan.spec and plan.spec.effect == "mutating"),
                    )
                    for plan in allowed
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
            [(plan.call_id, plan.prepared) for plan in allowed if plan.prepared and not plan.error],
            approved_call_ids=approved_call_ids,
            rejected_call_ids=rejected_call_ids,
            expected_contexts=(
                state.preflight_contexts("tool") if resuming_pending_batch else None
            ),
        )
        policy_decisions = {}
        for plan in allowed:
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
        internal_messages: list[dict[str, Any]] = []
        context_keys: set[str] = set()
        kind: ToolResultKind = "text"
        terminal_content = ""
        terminal_tool = ""
        policy_detail = ""
        prior_invalid, round_invalid = set(state.invalid_call_fingerprints), set()

        for plan_index, plan in enumerate(allowed):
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
                policy_detail = policy_detail or invalid_stop_detail(
                    fingerprints[plan.call_id], prior_invalid, round_invalid, truncated
                )
                continue

            await observer(ToolActivity("started", plan.call_id, plan.name, plan.arguments))
            invoked = memo.get(plan.cache_key, plan.spec, plan.prepared.parameters)
            cache_hit = invoked is not None
            if not cache_hit:
                state.tool_calls_used += cost
                try:
                    artifact_id = plan.call_id
                    invoked = await runtime.invoke(
                        context,
                        plan.prepared,
                        artifact_call_id=artifact_id,
                        progress_observer=observer,
                        progress_call_id=plan.call_id,
                        preflight_context=(
                            policy_decision.execution_context if policy_decision else None
                        ),
                    )
                except ToolInputError as exc:
                    error = str(exc)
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
            kind = group_kind(kind, plan.spec.result_kind)
            pending_tokens = sum(
                token_count(str(message.get("content") or "")) for message in tool_messages
            )
            assistant_tokens = token_count(
                json.dumps(assistant_message, ensure_ascii=False, separators=(",", ":"))
            )
            if max_single_tool_result_tokens is None:
                remaining_tokens = max(
                    0,
                    max_tool_result_tokens - buffer.tool_tokens - assistant_tokens - pending_tokens,
                )
                remaining_slots = max(1, max_tool_calls - state.tool_calls_used + 1)
            else:
                remaining_tokens = max(
                    0,
                    max_tool_result_tokens - buffer.tool_tokens - assistant_tokens - pending_tokens,
                )
                remaining_slots = max(1, len(allowed) - plan_index)
            result_tokens = remaining_tokens // remaining_slots
            if max_single_tool_result_tokens is not None:
                result_tokens = min(result_tokens, max_single_tool_result_tokens)
            visible_payload = invoked.result.visible_payload()
            if invoked.result.artifact_path:
                visible_payload = {
                    **visible_payload,
                    "execution_id": tool_execution_id(context.run_id, plan.call_id),
                }
            tool_message = {
                "role": "tool",
                "tool_call_id": plan.call_id,
                "content": render_tool_payload(
                    visible_payload,
                    summary=invoked.result.summary,
                    artifact_path=invoked.result.artifact_path,
                    max_tokens=result_tokens,
                ),
            }
            (
                transition_detail,
                tool_message,
                transition_messages,
                transition_failed,
            ) = await apply_after_tool(
                after_tool,
                invoked,
                state,
                assistant_message,
                tool_message,
                max_context_tokens,
                observer,
                call_id=plan.call_id,
                tool_name=plan.name,
                arguments=plan.arguments,
            )
            policy_detail = policy_detail or transition_detail
            tool_messages.append(tool_message)
            internal_messages.extend(transition_messages)
            if transition_failed:
                continue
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
            if invoked.result.terminal:
                terminal_content = invoked.result.terminal_content
                terminal_tool = invoked.name

        state.invalid_call_fingerprints = sorted(round_invalid)
        append_group(
            state,
            buffer,
            assistant_message,
            tool_messages,
            internal_messages=internal_messages,
            context_keys=context_keys,
            kind=kind,
        )
        if state_observer:
            await state_observer(state, buffer.tool_tokens)
        buffer = build_context_buffer(
            state,
            max_context_tokens=state_context_capacity(state, max_context_tokens),
            max_tool_tokens=max_tool_result_tokens,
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
