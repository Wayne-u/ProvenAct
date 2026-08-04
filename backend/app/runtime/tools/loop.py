from __future__ import annotations

from typing import Any

from app.runtime.tools.boundary import refresh_after_decision, refresh_boundary_context
from app.runtime.tools.planning import (
    assistant_tool_message,
    epoch_resume_error,
    keep_budgeted_plans,
    keep_required_plans,
    limit_reason,
    observe_planned_calls,
    plan_tool_call,
    rejected_tool_group,
)
from app.runtime.tools.context import build_context_buffer, state_context_capacity
from app.runtime.tools.contracts import ToolContext, ToolDecisionClient
from app.runtime.tools.groups import append_group
from app.runtime.tools.model_stream import request_tool_decision
from app.runtime.tools.outcome import ToolPolicy, tool_loop_outcome as _outcome
from app.runtime.tools.preflight import evaluate_preflight_batch
from app.runtime.tools.prompt_lineage import record_prompt_request
from app.runtime.tools.responses import finish_after_tools, finish_without_tools
from app.runtime.tools.round_execution import execute_tool_round
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import (
    AfterTool,
    AssistantStreamObserver,
    AssistantStreamUpdate,
    BoundaryInput,
    NarrativeObserver,
    PendingPreflight,
    StateObserver,
    ToolLoopOutcome,
    ToolLoopState,
    ToolObserver,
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
            "required"
            if tool_policy == "required" and state.round_index == 0
            else tool_choice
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
            settles_guidance = state.guidance_response_pending
            if settles_guidance:
                decision["_content_route"] = "answer"
                state.guidance_response_pending = False
            finished = await finish_without_tools(
                state,
                buffer,
                decision,
                usage,
                finish_reason=finish_reason,
                tool_required=(
                    not current_limit
                    and not settles_guidance
                    and tool_policy == "required"
                    and state.round_index == 0
                ),
                resuming_pending_batch=resuming_pending_batch,
                assistant_stream=assistant_stream,
            )
            if finished:
                return finished
            if not definitions or tool_policy == "disabled":
                raise RuntimeError("模型返回阶段进展但当前运行没有可继续调用的工具")
            state.round_index += 1
            continue
        state.guidance_response_pending = False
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
        preflight = await evaluate_preflight_batch(
            runtime,
            context,
            allowed,
            state,
            resuming=resuming_pending_batch,
            approved_call_ids=approved_call_ids,
            rejected_call_ids=rejected_call_ids,
        )
        fingerprints = preflight.fingerprints
        policy_decisions = preflight.decisions
        if preflight.approvals:
            state.pending_assistant = assistant_message
            state.pending_calls = [plan.raw for plan in allowed]
            state.pending_approvals = preflight.approvals
            state.pending_occurrences = preflight.occurrences
            state.pending_preflights = {
                call_id: PendingPreflight(
                    guard=preflight.guard_decisions[call_id].to_dict(),
                    tool=preflight.tool_decisions[call_id].to_dict(),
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
        executed = await execute_tool_round(
            allowed,
            deferred_plans,
            assistant_message,
            runtime=runtime,
            context=context,
            state=state,
            buffer=buffer,
            policy_decisions=policy_decisions,
            fingerprints=fingerprints,
            finish_reason=finish_reason,
            max_tool_calls=max_tool_calls,
            max_single_tool_result_tokens=max_single_tool_result_tokens,
            max_batch_tool_result_tokens=max_batch_tool_result_tokens,
            artifact_preview_chars=artifact_preview_chars,
            max_context_tokens=max_context_tokens,
            max_parallel_tools=max_parallel_tools,
            observer=observer,
            after_tool=after_tool,
        )
        append_group(
            state,
            buffer,
            assistant_message,
            executed.tool_messages,
            internal_messages=executed.internal_messages,
            context_keys=executed.context_keys,
            kind=executed.kind,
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
            terminal_content=executed.terminal_content,
            terminal_tool=executed.terminal_tool,
            policy_detail=executed.policy_detail,
            finish_reason=finish_reason,
        )
        if finished:
            return finished
