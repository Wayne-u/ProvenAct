from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from app.core.config import get_settings
from app.features.tasks.output import read_output_delta, task_output_path
from app.features.tasks.observations import TaskWatchPolicy
from app.features.tasks.registry import TaskCompletion, task_registry
from app.runtime.execution.powershell_analyzer import verify_shell_plan
from app.runtime.execution.powershell_effects import is_strictly_read_only
from app.runtime.execution.shell_executor import PowerShellExecutor, ShellExecutionResult
from app.runtime.execution.shell_models import ShellPlan
from app.runtime.execution.shell_output import ShellOutputCapture
from app.runtime.tools.contracts import DisplayField, ToolContext, ToolResult, ToolSpec
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.execution_profile import (
    serial_profile,
    workspace_read_profile,
    workspace_write_profile,
)
from app.runtime.tools.mutations import MutationRecorder
from app.runtime.workspace.locks import workspace_access_lock
from app.runtime.workspace.paths import Workspace


def resolve_shell_cwd(workspace: Workspace, plan: ShellPlan) -> str:
    cwd = Path(plan.cwd).expanduser()
    return str(cwd.resolve(strict=True) if cwd.is_absolute() else workspace.resolve(plan.cwd))


def shell_result_data(
    result: ShellExecutionResult,
    plan: ShellPlan,
    artifact_path: str,
) -> dict:
    return {
        "command": result.command,
        "cwd": result.cwd,
        "shell_version": plan.shell_version,
        "exit_code": result.exit_code,
        "stdout_tail": result.stdout_tail,
        "stderr_tail": result.stderr_tail,
        "elapsed_ms": result.elapsed_ms,
        "timed_out": result.timed_out,
        "command_succeeded": not result.timed_out and result.exit_code == 0,
        "completion_status": (
            "timed_out"
            if result.timed_out
            else ("completed" if result.exit_code == 0 else "command_nonzero")
        ),
        "truncated": result.truncated,
        "artifact_path": artifact_path,
        "result_scope": "process_exit_only",
    }


async def start_shell_task(
    workspace: Workspace,
    context: ToolContext,
    plan: ShellPlan,
    timeout_seconds: int | None,
) -> str:
    if not context.call_id:
        raise RuntimeError("Shell 调用缺少产物标识")
    profile = (
        workspace_read_profile(workspace.root)
        if is_strictly_read_only(plan)
        else workspace_write_profile(workspace.root)
    )

    execution_plan = {
        "shell_plan": plan.model_dump(mode="json"),
        "effect": profile.effect,
        "access": profile.access,
        "detached": True,
    }
    spawned: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def work(task_id: str) -> TaskCompletion:
        persisted = task_registry.execution_plan(task_id)
        try:
            persisted_plan = ShellPlan.model_validate(persisted.get("shell_plan"))
        except ValidationError as exc:
            raise RuntimeError("后台 Shell 执行计划无效") from exc
        persisted_profile = (
            workspace_read_profile(workspace.root)
            if is_strictly_read_only(persisted_plan)
            else workspace_write_profile(workspace.root)
        )
        if (
            not verify_shell_plan(persisted_plan)
            or persisted_plan.plan_sha256 != plan.plan_sha256
            or persisted.get("effect") != persisted_profile.effect
            or persisted.get("access") != persisted_profile.access
        ):
            raise RuntimeError("后台 Shell 执行计划在入队后发生变化")

        async def execute() -> tuple[ShellExecutionResult, str]:
            async with ShellOutputCapture(
                context.run_id,
                context.call_id,
            ) as capture:
                def observe_spawn(pid: int) -> None:
                    task_registry.update_running_result(
                        task_id,
                        {
                            "pid": pid,
                            "detached": True,
                            "shell_version": persisted_plan.shell_version,
                        },
                    )
                    if not spawned.done():
                        spawned.set_result(pid)

                result = await PowerShellExecutor().run(
                    workspace,
                    persisted_plan,
                    timeout_seconds=timeout_seconds,
                    output_sink=capture.write,
                    detached=True,
                    spawn_observer=observe_spawn,
                )
                artifact_path = capture.artifact_path
            return result, artifact_path

        execution = asyncio.create_task(execute())
        try:
            async with workspace_access_lock(persisted_profile):
                spawned_wait = asyncio.ensure_future(asyncio.shield(spawned))
                done, _pending = await asyncio.wait(
                    {execution, spawned_wait},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if execution in done:
                    await execution
            result, artifact_path = await execution
        except BaseException as exc:
            if not spawned.done():
                spawned.set_exception(exc)
            if not execution.done():
                execution.cancel()
                await asyncio.gather(execution, return_exceptions=True)
            raise
        failed = result.timed_out or result.exit_code != 0
        return TaskCompletion(
            "failed" if failed else "succeeded",
            shell_result_data(result, persisted_plan, artifact_path),
            (
                "Shell 命令执行超时"
                if result.timed_out
                else (f"Shell 命令退出码为 {result.exit_code}" if failed else "")
            ),
        )

    task_id = task_registry.submit(
        context.run_id,
        context.call_id,
        "detached_service",
        execution_plan,
        work,
    )
    await asyncio.shield(spawned)
    return task_id


async def start_join_shell_task(
    workspace: Workspace,
    context: ToolContext,
    plan: ShellPlan,
    timeout_seconds: int | None,
    mutation_recorder: MutationRecorder | None = None,
) -> tuple[str, dict]:
    if not context.call_id:
        raise RuntimeError("Shell 调用缺少产物标识")
    profile = (
        workspace_read_profile(workspace.root)
        if is_strictly_read_only(plan)
        else workspace_write_profile(workspace.root)
    )
    execution_plan = {
        "shell_plan": plan.model_dump(mode="json"),
        "effect": profile.effect,
        "access": profile.access,
        "detached": False,
    }
    task_id_ref: str | None = None

    async def observe_output(channel: str, text: str) -> None:
        if task_id_ref:
            await task_registry.observe_output(task_id_ref, channel, text)

    async def execute_work() -> TaskCompletion:
        async def execute() -> tuple[ShellExecutionResult, str]:
            async with ShellOutputCapture(
                context.run_id,
                context.call_id,
                progress_sink=observe_output,
            ) as capture:
                result = await PowerShellExecutor().run(
                    workspace,
                    plan,
                    timeout_seconds=timeout_seconds,
                    output_sink=capture.write,
                )
                return result, capture.artifact_path

        if profile.access == "workspace_write":
            if mutation_recorder:
                async with mutation_recorder.record_background_task(
                    context.run_id,
                    context.call_id,
                    "shell",
                ):
                    result, artifact_path = await execute()
            else:
                result, artifact_path = await execute()
        else:
            async with workspace_access_lock(profile):
                result, artifact_path = await execute()
        failed = result.timed_out or result.exit_code != 0
        return TaskCompletion(
            "failed" if failed else "succeeded",
            shell_result_data(result, plan, artifact_path),
            (
                "Shell 命令执行超时"
                if result.timed_out
                else (f"Shell 命令退出码为 {result.exit_code}" if failed else "")
            ),
        )

    execution = asyncio.create_task(execute_work())
    try:
        done, _pending = await asyncio.wait(
            {execution},
            timeout=get_settings().shell_foreground_yield_seconds,
        )
    except asyncio.CancelledError:
        execution.cancel()
        await asyncio.gather(execution, return_exceptions=True)
        raise
    if execution in done:
        completion = await execution
        return "", {
            "status": completion.status,
            "result": completion.result,
            "error": completion.error,
        }

    async def join_work(_task_id: str) -> TaskCompletion:
        return await execution

    task_id_ref = task_registry.submit(
        context.run_id,
        context.call_id,
        "shell_join",
        execution_plan,
        join_work,
    )
    return task_id_ref, await task_registry.read(context.run_id, task_id_ref)


WatchTerm = Annotated[str, Field(min_length=1, max_length=80)]


class TaskWatchInput(BaseModel):
    milestone_terms: tuple[WatchTerm, ...] = Field(default=(), max_length=8)
    urgent_terms: tuple[WatchTerm, ...] = Field(default=(), max_length=8)
    min_interval_seconds: int = Field(default=120, ge=60, le=900)
    silence_seconds: int | None = Field(default=None, ge=120, le=3600)

    @field_validator("milestone_terms", "urgent_terms")
    @classmethod
    def normalize_terms(cls, terms: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(term.strip().casefold() for term in terms)
        if any(not term for term in normalized):
            raise ValueError("观察关键词不能为空")
        return tuple(dict.fromkeys(normalized))

    @model_validator(mode="after")
    def require_condition(self) -> "TaskWatchInput":
        urgent = set(self.urgent_terms)
        self.milestone_terms = tuple(
            term for term in self.milestone_terms if term not in urgent
        )
        if not self.milestone_terms and not self.urgent_terms and not self.silence_seconds:
            raise ValueError("选择性观察至少需要一个关键词或静默时间")
        return self

    def policy(self) -> TaskWatchPolicy:
        return TaskWatchPolicy(
            self.milestone_terms,
            self.urgent_terms,
            self.min_interval_seconds,
            self.silence_seconds,
        )


class TaskStatusInput(BaseModel):
    task_id: str = Field(min_length=36, max_length=36)
    action: Literal["inspect", "wait"] = "inspect"
    cursor: int = Field(default=0, ge=0)
    watch: TaskWatchInput | None = None

    @model_validator(mode="after")
    def validate_watch_action(self) -> "TaskStatusInput":
        if self.watch and self.action != "wait":
            raise ValueError("选择性观察只能与 wait 动作一起使用")
        return self


class TaskCancelInput(BaseModel):
    task_id: str = Field(min_length=36, max_length=36)


def _utc_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


async def task_status(context: ToolContext, value: BaseModel) -> ToolResult:
    params = TaskStatusInput.model_validate(value)
    data = await task_registry.read(context.run_id, params.task_id)
    active = data["status"] in {"queued", "running", "canceling"}
    if params.action == "wait" and active and data["kind"] != "shell_join":
        raise ToolFailure(
            "只有与当前回答关联的 Shell 任务可以暂停运行等待",
            code="TASK_NOT_JOINABLE",
            retryable=False,
        )
    output_path = task_output_path(data["run_id"], data["call_id"])
    try:
        output = read_output_delta(
            output_path,
            cursor=params.cursor,
            max_bytes=32 * 1024,
        )
    except ValueError as exc:
        raise ToolFailure(str(exc), code="TASK_CURSOR_INVALID", retryable=False) from exc
    started_at = _utc_datetime(data["started_at"])
    now = datetime.now(UTC)
    elapsed_end = _utc_datetime(data["finished_at"]) or now
    data.update(
        {
            "output_delta": output.content,
            "output_cursor": output.end,
            "omitted_bytes": output.omitted_bytes,
            "elapsed_seconds": (
                max(0, int((elapsed_end - started_at).total_seconds()))
                if started_at
                else 0
            ),
            "last_output_age_seconds": (
                max(0, int(now.timestamp() - output_path.stat().st_mtime))
                if output_path.is_file()
                else None
            ),
            "observation_reason": (
                "terminal"
                if not active
                else (
                    "selective_wait"
                    if params.watch
                    else ("terminal_wait" if params.action == "wait" else "inspection")
                )
            ),
            "wait_requested": params.action == "wait" and active,
            "observation_policy": params.watch.model_dump() if params.watch else None,
        }
    )
    if params.action == "wait" and active and params.watch:
        if not task_registry.watch(
            context.run_id,
            params.task_id,
            params.watch.policy(),
            cursor=output.end,
        ):
            raise ToolFailure(
                "Shell 任务已经结束，无法注册输出观察",
                code="TASK_NOT_ACTIVE",
                retryable=True,
            )
    result = data["result"]
    terminal = not active
    return ToolResult(
        data,
        f"后台任务状态：{data['status']}",
        [
            DisplayField("任务", data["task_id"]),
            DisplayField("状态", data["status"]),
        ],
        model_payload=data,
        context_key=(
            f"runtime:task:{data['task_id']}:{data['status']}:{output.end}:"
            f"{data['observation_reason']}"
        ),
        artifact_path=str(
            result.get("artifact_path") or (output_path if output_path.is_file() else "")
        ),
        is_error=terminal and data["status"] != "succeeded",
    )


async def task_cancel(context: ToolContext, value: BaseModel) -> ToolResult:
    params = TaskCancelInput.model_validate(value)
    data = await task_registry.cancel(context.run_id, params.task_id)
    return ToolResult(
        data,
        f"后台任务状态：{data['status']}",
        [
            DisplayField("任务", data["task_id"]),
            DisplayField("状态", data["status"]),
        ],
        model_payload=data,
        context_key=f"runtime:task:{data['task_id']}:{data['status']}",
        is_error=data["status"] == "interrupted",
    )


def task_status_fields(value: BaseModel | dict[str, Any]) -> list[DisplayField]:
    if isinstance(value, BaseModel):
        params = TaskStatusInput.model_validate(value).model_dump()
    else:
        params = value
    fields = [
        DisplayField("任务", str(params.get("task_id") or "")),
        DisplayField(
            "动作",
            "等待任务" if params.get("action", "inspect") == "wait" else "查看增量",
        ),
        DisplayField("游标", str(params.get("cursor", 0))),
    ]
    watch = params.get("watch")
    if not isinstance(watch, dict):
        return fields
    milestone_terms = [str(item) for item in watch.get("milestone_terms") or []]
    urgent_terms = [str(item) for item in watch.get("urgent_terms") or []]
    if milestone_terms:
        fields.append(DisplayField("里程碑关键词", milestone_terms))
    if urgent_terms:
        fields.append(DisplayField("紧急关键词", urgent_terms))
    fields.append(DisplayField("最小观察间隔", f"{watch.get('min_interval_seconds', 120)} 秒"))
    if watch.get("silence_seconds") is not None:
        fields.append(DisplayField("静默唤醒", f"{watch['silence_seconds']} 秒"))
    return fields


def _cancel_fields(value: BaseModel) -> list[DisplayField]:
    return [DisplayField("任务", TaskCancelInput.model_validate(value).task_id)]


def shell_task_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            "task_status",
            "查看后台任务",
            "按输出游标立即查看 Shell 增量；需要停止当前工作时，可等待终态或一次有价值的输出事件。",
            TaskStatusInput,
            task_status,
            task_status_fields,
            result_kind="execution",
            capabilities=frozenset({"process_execute"}),
        ),
        ToolSpec(
            "task_cancel",
            "取消后台任务",
            "取消当前项目中仍在运行的真实 task_id，并终止其进程树。",
            TaskCancelInput,
            task_cancel,
            _cancel_fields,
            result_kind="control",
            capabilities=frozenset({"process_execute"}),
            execution=serial_profile(effect="mutating"),
        ),
    ]
