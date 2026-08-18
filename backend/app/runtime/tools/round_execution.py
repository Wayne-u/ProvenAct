from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.runtime.usage import add_model_usage

from .batch import execute_ready_batch
from .citations import citation_key
from .context import ToolContextBuffer, visible_context_keys
from .contracts import ToolContext, ToolResultKind
from .denials import project_policy_denial
from .errors import ToolFailure
from .failures import render_failure_payload
from .planning import (
    ToolCallPlan,
    deferred_tool_message,
    group_kind,
    invalid_stop_detail,
)
from .policy import PolicyEvaluation
from .projection import project_tool_result, result_token_budget
from .runtime import ToolRuntime
from .state import (
    AfterTool,
    ToolActivity,
    ToolLoopState,
    ToolObserver,
    observe_finished_durably,
)
from .transitions import apply_after_tool


@dataclass(frozen=True)
class ExecutedRound:
    tool_messages: list[dict[str, Any]]
    internal_messages: list[dict[str, Any]]
    context_keys: set[str]
    kind: ToolResultKind
    terminal_content: str
    terminal_tool: str
    policy_detail: str


async def execute_tool_round(
    allowed: list[ToolCallPlan],
    deferred_plans: list[ToolCallPlan],
    assistant_message: dict[str, Any],
    *,
    runtime: ToolRuntime,
    context: ToolContext,
    state: ToolLoopState,
    buffer: ToolContextBuffer,
    policy_decisions: dict[str, PolicyEvaluation],
    fingerprints: dict[str, str],
    finish_reason: str,
    max_tool_calls: int,
    max_single_tool_result_tokens: int | None,
    max_batch_tool_result_tokens: int | None,
    artifact_preview_chars: int | None,
    max_context_tokens: int,
    max_parallel_tools: int,
    observer: ToolObserver,
    after_tool: AfterTool | None,
) -> ExecutedRound:
    tool_messages = [
        await deferred_tool_message(deferred, observer) for deferred in deferred_plans
    ]
    internal_messages: list[dict[str, Any]] = []
    context_keys: set[str] = set()
    kind: ToolResultKind = "text"
    terminal_content = ""
    terminal_tool = ""
    policy_detail = ""
    prior_invalid = set(state.invalid_call_fingerprints)
    round_invalid: set[str] = set()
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
            await observer(
                ToolActivity(
                    "failed",
                    plan.call_id,
                    plan.name,
                    plan.arguments,
                    error=str(failure),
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
                fingerprints[plan.call_id],
                prior_invalid,
                round_invalid,
                truncated,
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
        if invoked.result.context_key and (
            not invoked.result.context_key_requires_inline or not invoked.result.artifact_path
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
        if invoked.result.model_content:
            internal_messages.append(
                {"role": "user", "content": invoked.result.model_content}
            )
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
        str(message.get("tool_call_id") or ""): message for message in tool_messages
    }
    ordered_messages = [
        message_by_call[str(call.get("id") or "")]
        for call in assistant_message.get("tool_calls") or []
    ]
    return ExecutedRound(
        ordered_messages,
        internal_messages,
        context_keys,
        kind,
        terminal_content,
        terminal_tool,
        policy_detail,
    )
