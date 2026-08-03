from __future__ import annotations

from typing import Any

from app.runtime.tools.batch import execute_ready_batch
from app.runtime.tools.boundary import refresh_after_decision, refresh_boundary_context
from app.runtime.tools.planning import (
    assistant_tool_message,
    deferred_tool_message,
    epoch_resume_error,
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
from app.runtime.tools.context import build_context_buffer, state_context_capacity
from app.runtime.tools.context import visible_context_keys
from app.runtime.tools.contracts import ToolContext, ToolDecisionClient, ToolResultKind
from app.runtime.tools.denials import project_policy_denial
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.failures import render_failure_payload
from app.runtime.tools.groups import append_group
from app.runtime.tools.model_stream import request_tool_decision
from app.runtime.tools.outcome import ToolPolicy, tool_loop_outcome as _outcome
from app.runtime.tools.transitions import apply_after_tool
from app.runtime.tools.policy import (
    advance_call_counts,
    canonical_call_fingerprint,
    merge_policy_evaluations,
)
from app.runtime.tools.projection import (
    project_tool_result,
    result_token_budget,
)
from app.runtime.tools.prompt_lineage import record_prompt_request
from app.runtime.tools.responses import finish_after_tools, finish_without_tools
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import (
    AfterTool,
    AssistantStreamObserver,
    AssistantStreamUpdate,
    BoundaryInput,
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
    assistant_stream: AssistantStreamObserver | None = None,
    tool_choice: str = "auto",
    tool_policy: ToolPolicy = "auto",
    required_first_tool_names: frozenset[str] = frozenset(),
    max_calls_per_round: int | None = None,
    max_single_tool_result_tokens: int | None = None,
    max_batch_tool_result_tokens: int | None = None,
    artifact_preview_chars: int | None = None,
    after_tool: AfterTool | None = None,
    state_observer: StateObserver | None = None,
    approved_call_ids: frozenset[str] = frozenset(),
    rejected_call_ids: frozenset[str] = frozenset(),
    max_parallel_tools: int = 4,
    boundary_input: BoundaryInput | None = None,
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
    finish_reason = ""
    while True:
        usage: dict[str, Any] = {}
        resuming_pending_batch = bool(state.pending_calls)
        remaining_budget = max(0, max_tool_calls - state.tool_calls_used)
        refreshed = await refresh_boundary_context(
            boundary_input,
            state,
            state_observer,
            buffer,
            max_context_tokens=state_context_capacity(state, max_context_tokens),
            max_tool_tokens=max_tool_result_tokens,
        )
        if refreshed:
            buffer = refreshed
        current_limit = limit_reason(
            state,
            max_rounds=max_rounds,
            max_tool_calls=max_tool_calls,
            budget_tools_available=(
                tool_policy == "required" and runtime.registry.has_budget_exempt_tools
            ),
        )
        if current_limit:
            return _outcome(
                state,
                buffer,
                finish_reason=finish_reason,
                stop_reason=current_limit,
            )
        definitions = runtime.definitions()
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
            request_messages = buffer.messages
            record_prompt_request(state, request_messages, definitions)
            decision, usage = await request_tool_decision(
                client,
                request_messages,
                definitions,
                thinking_effort=thinking_effort,
                tool_choice=current_choice,
                max_tokens=max_output_tokens,
                observer=assistant_stream,
            )
            add_model_usage(state, usage)
            state.call_usages.append(
                {
                    **usage,
                    "purpose": "tool_decision",
                    "prefix_hash": state.prefix_hash,
                }
            )
            finish_reason = usage.get("finish_reason", "")
            calls = decision.get("tool_calls") or []
            refreshed = await refresh_after_decision(
                boundary_input,
                state,
                state_observer,
                buffer,
                decision,
                assistant_stream,
                max_context_tokens=state_context_capacity(state, max_context_tokens),
                max_tool_tokens=max_tool_result_tokens,
            )
            if refreshed:
                buffer = refreshed
                state.round_index += 1
                continue
        if tool_policy == "disabled" and calls:
            raise RuntimeError("模型调用了本轮未提供的工具")
        if not calls:
            return await finish_without_tools(
                state,
                buffer,
                decision,
                usage,
                finish_reason=finish_reason,
                tool_required=(
                    not current_limit and tool_policy == "required" and state.round_index == 0
                ),
                resuming_pending_batch=resuming_pending_batch,
                assistant_stream=assistant_stream,
            )
        if assistant_stream and not resuming_pending_batch:
            await assistant_stream(
                AssistantStreamUpdate(
                    "finished",
                    (decision.get("content") or "").strip(),
                    "continued",
                )
            )

        overflow_calls = []
        if max_calls_per_round is not None:
            overflow_calls = calls[max_calls_per_round:]
            calls = calls[:max_calls_per_round]
        plans = [plan_tool_call(call, runtime) for call in calls]
        original_plans = list(plans)
        overflow_plans = [plan_tool_call(call, runtime) for call in overflow_calls]
        exclusive = [plan for plan in plans if plan.spec and plan.spec.exclusive_round]
        if len(exclusive) > 1:
            assistant, results = await rejected_tool_group(
                decision,
                calls,
                runtime,
                observer,
                "同一批只能激活一个 Skill，请重新选择并单独调用",
                error_code="MULTIPLE_SKILLS_IN_BATCH",
            )
            append_group(state, buffer, assistant, results, context_keys=set(), kind="control")
            state.round_index += 1
            if state_observer:
                await state_observer(state, buffer.tool_tokens)
                buffer = build_context_buffer(
                    state,
                    max_context_tokens=state_context_capacity(state, max_context_tokens),
                    max_tool_tokens=max_tool_result_tokens,
                )
            buffer.ensure_within_limits()
            continue
        deferred_plans = []
        if exclusive and len(plans) > 1:
            selected = exclusive[0]
            deferred_plans = [plan for plan in plans if plan.call_id != selected.call_id]
            plans = [selected]
        resume_error = epoch_resume_error(plans, state.epoch_resume_paths)
        if resume_error:
            assistant, results = await rejected_tool_group(
                decision,
                calls,
                runtime,
                observer,
                resume_error,
            )
            append_group(state, buffer, assistant, results, context_keys=set(), kind="control")
            state.round_index += 1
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
            await observe_planned_calls(original_plans, overflow_plans, observer)
        if state.round_index == 0 and required_first_tool_names:
            plans = await keep_required_plans(
                plans,
                required_first_tool_names,
                observer,
                missing_error="模型首轮未有效调用要求的工具",
                rejected_error="显式知识范围的首批调用只允许知识工具",
            )
        allowed = await keep_budgeted_plans(plans, remaining_budget, observer)
        if not allowed:
            return _outcome(
                state,
                buffer,
                finish_reason=finish_reason,
                stop_reason="budget_exhausted",
            )

        included_ids = {plan.call_id for plan in [*allowed, *deferred_plans]}
        assistant_plans = [
            plan for plan in original_plans if plan.call_id in included_ids
        ]
        assistant_message = assistant_tool_message(decision, assistant_plans)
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
                        bool(plan.spec and plan.spec.declared_effect == "mutating"),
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
                if plan.prepared and not plan.failure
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
                if plan.prepared and not plan.failure
            ],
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
        for deferred in deferred_plans:
            tool_messages.append(await deferred_tool_message(deferred, observer))
        internal_messages: list[dict[str, Any]] = []
        context_keys: set[str] = set()
        kind: ToolResultKind = "text"
        terminal_content = ""
        terminal_tool = ""
        policy_detail = ""
        prior_invalid, round_invalid = set(state.invalid_call_fingerprints), set()
        outcomes = {}

        for plan_index, plan in enumerate(allowed):
            cost = plan.spec.budget_cost if plan.spec else 1
            policy_decision = policy_decisions.get(plan.call_id)
            if policy_decision and policy_decision.action == "deny":
                tool_messages.append(await project_policy_denial(plan, policy_decision, observer))
                state.tool_calls_used += cost
                continue
            if plan.failure or not plan.prepared:
                failure = plan.failure or ToolFailure("工具调用缺少有效执行计划")
                truncated = finish_reason == "length"
                if truncated:
                    failure = ToolFailure(
                        "模型输出达到上限，工具参数被截断；请将实现拆成更小文件或调用，"
                        "下一轮重新生成完整 JSON",
                    )
                error = str(failure)
                await observer(
                    ToolActivity(
                        "failed",
                        plan.call_id,
                        plan.name,
                        plan.arguments,
                        error=error,
                        error_code=failure.code,
                    )
                )
                tool_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": plan.call_id,
                        "content": render_failure_payload(failure),
                    }
                )
                state.tool_calls_used += cost
                policy_detail = policy_detail or invalid_stop_detail(
                    fingerprints[plan.call_id], prior_invalid, round_invalid, truncated
                )
                continue

            if plan.call_id not in outcomes:
                outcomes.update(
                    await execute_ready_batch(
                        allowed,
                        plan_index,
                        runtime=runtime,
                        context=context,
                        resource_versions=state.resource_versions,
                        visible_context_keys=visible_context_keys(state),
                        policy_decisions=policy_decisions,
                        max_parallel=max_parallel_tools,
                        observer=observer,
                    )
                )

            outcome = outcomes.pop(plan.call_id)
            if outcome.failure:
                state.tool_calls_used += cost
                tool_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": plan.call_id,
                        "content": render_failure_payload(outcome.failure),
                    }
                )
                continue
            invoked = outcome.invoked
            if invoked is None:
                raise RuntimeError("工具运行时未返回结果")
            state.tool_calls_used += cost
            for model_usage in invoked.result.model_usages:
                add_model_usage(state, model_usage)
            state.resource_versions.update(invoked.result.resource_versions)

            for citation in invoked.result.citations:
                key = citation_key(citation)
                if key not in state.evidence_ids:
                    state.evidence_ids[key] = f"E{len(state.evidence_ids) + 1}"
                citation["evidence_id"] = state.evidence_ids[key]
            state.citations.extend(invoked.result.citations)
            kind = group_kind(kind, plan.spec.result_kind)
            remaining_slots = (
                max(1, max_tool_calls - state.tool_calls_used + 1)
                if max_single_tool_result_tokens is None
                else max(1, len(allowed) - plan_index)
            )
            result_tokens = result_token_budget(
                active_tool_tokens=buffer.tool_tokens,
                assistant_message=assistant_message,
                pending_messages=tool_messages,
                active_max_tokens=buffer.max_tool_tokens,
                batch_max_tokens=max_batch_tool_result_tokens,
                single_max_tokens=max_single_tool_result_tokens,
                remaining_slots=remaining_slots,
            )
            projected_content = project_tool_result(
                runtime,
                context,
                invoked,
                call_id=plan.call_id,
                max_tokens=result_tokens,
                artifact_preview_chars=artifact_preview_chars,
            )
            if (
                invoked.result.context_key
                and (
                    not invoked.result.context_key_requires_inline
                    or not invoked.result.artifact_path
                )
            ):
                context_keys.add(invoked.result.context_key)
            tool_message = {
                "role": "tool",
                "tool_call_id": plan.call_id,
                "content": projected_content,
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
            path = str(plan.arguments.get("path") or "")
            if plan.name in {"read_file", "edit_file"} and path in state.epoch_resume_paths:
                state.epoch_resume_paths.remove(path)
            await observe_finished_durably(
                observer,
                ToolActivity(
                    "finished",
                    plan.call_id,
                    plan.name,
                    plan.arguments,
                    invoked=invoked,
                ),
            )
            if invoked.result.terminal:
                terminal_content = invoked.result.terminal_content
                terminal_tool = invoked.name

        state.invalid_call_fingerprints = sorted(round_invalid)
        message_by_call = {
            str(message.get("tool_call_id") or ""): message
            for message in tool_messages
        }
        tool_messages = [
            message_by_call[str(call.get("id") or "")]
            for call in assistant_message.get("tool_calls") or []
        ]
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
        refreshed = await refresh_boundary_context(
            boundary_input,
            state,
            state_observer,
            buffer,
            max_context_tokens=state_context_capacity(state, max_context_tokens),
            max_tool_tokens=max_tool_result_tokens,
        )
        if refreshed:
            buffer = refreshed
            continue
        finished = finish_after_tools(
            state,
            buffer,
            terminal_content=terminal_content,
            terminal_tool=terminal_tool,
            policy_detail=policy_detail,
            finish_reason=finish_reason,
        )
        if finished:
            return finished
