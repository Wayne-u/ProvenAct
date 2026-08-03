from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from app.runtime.tools.contracts import InvokedTool, ToolContext, ToolRegistry, ToolSpec
from app.runtime.tools.execution_profile import ToolExecutionProfile
from app.runtime.tools.state import ToolActivity, ToolObserver
from app.runtime.workspace.locks import (
    workspace_access_lock,
    workspace_shell_start_lock,
)

if TYPE_CHECKING:
    from app.runtime.tools.mutations import MutationRecorder
    from app.runtime.tools.policy import PolicyEvaluation, ToolCallGuard, ToolPolicy


ArtifactWriter = Callable[[str, str, dict[str, Any], int | None], str]
AccessGuard = Callable[[ToolContext, ToolExecutionProfile], None]


async def _finish_shielded(task: asyncio.Task):
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                return task.result()


@dataclass(frozen=True)
class PreparedToolCall:
    spec: ToolSpec
    parameters: BaseModel

    @property
    def arguments(self) -> dict[str, Any]:
        return self.parameters.model_dump(mode="json")


class ToolRuntime:
    """Validates and invokes registered tools without owning feature persistence."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        artifact_writer: ArtifactWriter | None = None,
        policy: ToolPolicy | None = None,
        call_guard: ToolCallGuard | None = None,
        mutation_recorder: MutationRecorder | None = None,
        access_guard: AccessGuard | None = None,
    ) -> None:
        self.registry = registry
        self.artifact_writer = artifact_writer
        if policy is None:
            from app.runtime.tools.policy import AllowAllPolicy

            policy = AllowAllPolicy()
        self.policy = policy
        if call_guard is None:
            from app.runtime.tools.policy import AllowAllCallGuard

            call_guard = AllowAllCallGuard()
        self.call_guard = call_guard
        self.mutation_recorder = mutation_recorder
        self.access_guard = access_guard

    def definitions(
        self,
        allowed_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        return self.registry.definitions(allowed_names=allowed_names)

    def prepare(self, name: str, arguments: dict[str, Any]) -> PreparedToolCall:
        spec = self.registry.get(name)
        return PreparedToolCall(spec, spec.validate(arguments))

    async def preflight(
        self,
        context: ToolContext,
        calls: list[tuple[str, PreparedToolCall]],
        *,
        approved_call_ids: frozenset[str] = frozenset(),
        rejected_call_ids: frozenset[str] = frozenset(),
        expected_contexts: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, PolicyEvaluation]:
        from app.runtime.tools.policy import PolicyEvaluation

        decisions: dict[str, PolicyEvaluation] = {}
        for call_id, prepared in calls:
            if call_id in rejected_call_ids:
                decisions[call_id] = PolicyEvaluation(
                    "deny", "用户拒绝了本次工具调用"
                )
                continue
            evaluated = self.policy.evaluate(context, prepared)
            decision = await evaluated if inspect.isawaitable(evaluated) else evaluated
            if context.agent_mode == "plan" and decision.action != "deny":
                profile = prepared.spec.resolve_execution(
                    prepared.parameters,
                    decision.execution_context,
                )
                if profile.effect == "mutating":
                    decision = PolicyEvaluation(
                        "deny",
                        "Plan Mode 只允许读取和规划；该工具调用会修改状态",
                        execution_context=decision.execution_context,
                        failure_code="POLICY_DENIED",
                    )
            expected = (expected_contexts or {}).get(call_id)
            if expected is not None and decision.execution_context != expected:
                decision = PolicyEvaluation(
                    "deny",
                    "工具调用在批准后的 preflight 计划已变化",
                    execution_context=decision.execution_context,
                )
            elif decision.action == "approval" and call_id in approved_call_ids:
                decision = PolicyEvaluation(
                    "allow",
                    requests=decision.requests,
                    execution_context=decision.execution_context,
                )
            decisions[call_id] = decision
        return decisions

    async def guard_calls(
        self,
        context: ToolContext,
        calls: list[tuple[str, str, dict[str, Any], str, int]],
        *,
        approved_call_ids: frozenset[str] = frozenset(),
        rejected_call_ids: frozenset[str] = frozenset(),
        expected_contexts: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, PolicyEvaluation]:
        from app.runtime.tools.policy import PolicyEvaluation

        decisions: dict[str, PolicyEvaluation] = {}
        for call_id, tool_name, arguments, fingerprint, occurrence in calls:
            if call_id in rejected_call_ids:
                decisions[call_id] = PolicyEvaluation("deny", "用户拒绝了本次工具调用")
                continue
            evaluated = self.call_guard.evaluate(
                context,
                tool_name,
                arguments,
                fingerprint,
                occurrence,
            )
            decision = await evaluated if inspect.isawaitable(evaluated) else evaluated
            expected = (expected_contexts or {}).get(call_id)
            if expected is not None and decision.execution_context != expected:
                decision = PolicyEvaluation(
                    "deny",
                    "工具循环守卫在批准后的上下文已变化",
                    execution_context=decision.execution_context,
                )
            elif decision.action == "approval" and call_id in approved_call_ids:
                decision = PolicyEvaluation(
                    "allow",
                    requests=decision.requests,
                    execution_context=decision.execution_context,
                )
            decisions[call_id] = decision
        return decisions

    async def invoke(
        self,
        context: ToolContext,
        prepared: PreparedToolCall,
        *,
        artifact_call_id: str,
        progress_observer: ToolObserver | None = None,
        progress_call_id: str | None = None,
        preflight_context: dict[str, Any] | None = None,
        execution_profile: ToolExecutionProfile | None = None,
    ) -> InvokedTool:
        async def report(channel: str, content: str) -> None:
            if progress_observer:
                await progress_observer(
                    ToolActivity(
                        "progress",
                        progress_call_id or artifact_call_id,
                        prepared.spec.name,
                        prepared.arguments,
                        progress_channel=channel,
                        progress_text=content,
                    )
                )

        invocation_context = replace(
            context,
            call_id=artifact_call_id,
            progress_sink=report if progress_observer else None,
            preflight=dict(preflight_context or {}),
        )
        profile = execution_profile or prepared.spec.resolve_execution(
            prepared.parameters,
            preflight_context,
        )
        guarded_shell_start = (
            prepared.spec.name == "shell"
            and profile.access == "workspace_write"
            and profile.access_lock == "handler"
        )
        if self.access_guard and not guarded_shell_start:
            self.access_guard(context, profile)

        async def execute_handler():
            if not profile.records_workspace_mutation or not self.mutation_recorder:
                return await prepared.spec.handler(
                    invocation_context,
                    prepared.parameters,
                )
            if profile.access == "path_write":
                result = await prepared.spec.handler(
                    invocation_context,
                    prepared.parameters,
                )
                if not result.workspace_mutations:
                    raise RuntimeError(
                        f"路径写工具 {prepared.spec.name} 未返回精确变更回执"
                    )
                changed_paths = await self.mutation_recorder.record_receipts(
                    context.run_id,
                    artifact_call_id,
                    prepared.spec.name,
                    result.workspace_mutations,
                )
                result.workspace_changes = tuple(
                    sorted(
                        {*changed_paths, *(result.workspace_changes or ())},
                        key=str.casefold,
                    )
                )
                return result
            async with self.mutation_recorder.record(
                context.run_id, artifact_call_id, prepared.spec.name
            ) as changed_paths:
                result = await prepared.spec.handler(
                    invocation_context,
                    prepared.parameters,
                )
            result.workspace_changes = tuple(
                sorted(
                    {*changed_paths, *(result.workspace_changes or ())},
                    key=str.casefold,
                )
            )
            return result

        async def execute_with_access():
            if guarded_shell_start:
                if profile.workspace_root is None:
                    raise RuntimeError("Shell 执行计划缺少工作区")
                async with workspace_shell_start_lock(profile.workspace_root):
                    if self.access_guard:
                        self.access_guard(context, profile)
                    return await execute_handler()
            if profile.acquires_runtime_access:
                async with workspace_access_lock(profile):
                    return await execute_handler()
            return await execute_handler()

        if profile.access == "path_write":
            execution_task = asyncio.create_task(execute_with_access())
            try:
                result = await asyncio.shield(execution_task)
            except asyncio.CancelledError as canceled:
                await _finish_shielded(execution_task)
                raise canceled
        else:
            result = await execute_with_access()
        if result.terminal and not result.terminal_content.strip():
            raise RuntimeError(f"终止工具 {prepared.spec.name} 未提供最终内容")
        if self.artifact_writer and not result.artifact_path:
            result.artifact_path = self.artifact_writer(
                context.run_id,
                artifact_call_id,
                result.data,
                None,
            )
        return InvokedTool(
            prepared.spec.name,
            prepared.spec.display_name,
            prepared.spec.format_parameters(prepared.parameters),
            result,
        )

    def persist_result_artifact(
        self,
        context: ToolContext,
        call_id: str,
        invoked: InvokedTool,
        *,
        threshold_tokens: int,
    ) -> None:
        if invoked.result.artifact_path or not self.artifact_writer:
            return
        invoked.result.artifact_path = self.artifact_writer(
            context.run_id,
            call_id,
            invoked.result.data,
            threshold_tokens,
        )
        if not invoked.result.artifact_path:
            raise RuntimeError("工具结果超出首次暴露额度，但 Artifact 未持久化")
