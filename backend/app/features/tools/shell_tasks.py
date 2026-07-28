from __future__ import annotations

from pydantic import BaseModel, Field, ValidationError

from app.features.chat.tasks.registry import TaskCompletion, task_registry
from app.features.chat.workspace.mutations import WorkspaceMutationRecorder
from app.runtime.execution.powershell_analyzer import verify_shell_plan
from app.runtime.execution.powershell_effects import is_strictly_read_only
from app.runtime.execution.shell_executor import PowerShellExecutor, ShellExecutionResult
from app.runtime.execution.shell_models import ShellPlan
from app.runtime.execution.shell_output import ShellOutputCapture
from app.runtime.tools.contracts import DisplayField, ToolContext, ToolResult, ToolSpec
from app.runtime.tools.execution_profile import (
    serial_profile,
    workspace_read_profile,
    workspace_write_profile,
)
from app.runtime.workspace.locks import workspace_access_lock
from app.runtime.workspace.paths import Workspace


def shell_result_data(
    result: ShellExecutionResult,
    plan: ShellPlan,
    artifact_path: str,
) -> dict:
    return {
        "command": result.command,
        "cwd": plan.cwd,
        "shell_version": plan.shell_version,
        "exit_code": result.exit_code,
        "stdout_tail": result.stdout_tail,
        "stderr_tail": result.stderr_tail,
        "elapsed_ms": result.elapsed_ms,
        "timed_out": result.timed_out,
        "truncated": result.truncated,
        "artifact_path": artifact_path,
        "result_scope": "process_exit_only",
    }


def start_shell_task(
    workspace: Workspace,
    context: ToolContext,
    plan: ShellPlan,
    timeout_seconds: int,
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
    }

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
                result = await PowerShellExecutor().run(
                    workspace,
                    persisted_plan,
                    timeout_seconds=timeout_seconds,
                    output_sink=capture.write,
                )
                artifact_path = capture.artifact_path
            return result, artifact_path

        async with workspace_access_lock(persisted_profile):
            if persisted_profile.records_workspace_mutation:
                async with WorkspaceMutationRecorder(workspace).record_background_task(
                    context.run_id,
                    context.call_id,
                    "shell",
                ):
                    result, artifact_path = await execute()
            else:
                result, artifact_path = await execute()
        failed = result.timed_out or result.exit_code != 0
        return TaskCompletion(
            "failed" if failed else "succeeded",
            shell_result_data(result, persisted_plan, artifact_path),
            (
                "Shell 命令执行超时"
                if result.timed_out
                else (f"Shell 命令退出码 {result.exit_code}" if failed else "")
            ),
        )

    return task_registry.submit(
        context.run_id,
        context.call_id,
        "shell",
        execution_plan,
        work,
    )


class TaskStatusInput(BaseModel):
    task_id: str = Field(min_length=36, max_length=36)
    wait_seconds: int = Field(default=1, ge=0, le=30)


class TaskCancelInput(BaseModel):
    task_id: str = Field(min_length=36, max_length=36)


async def task_status(context: ToolContext, value: BaseModel) -> ToolResult:
    params = TaskStatusInput.model_validate(value)
    data = await task_registry.read(
        context.run_id,
        params.task_id,
        wait_seconds=params.wait_seconds,
    )
    result = data["result"]
    terminal = data["status"] not in {"queued", "running"}
    return ToolResult(
        data,
        f"后台任务状态：{data['status']}",
        [
            DisplayField("任务", data["task_id"]),
            DisplayField("状态", data["status"]),
        ],
        model_payload=data,
        context_key=f"runtime:task:{data['task_id']}:{data['status']}",
        artifact_path=str(result.get("artifact_path") or ""),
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


def _status_fields(value: BaseModel) -> list[DisplayField]:
    params = TaskStatusInput.model_validate(value)
    return [
        DisplayField("任务", params.task_id),
        DisplayField("等待", f"{params.wait_seconds} 秒"),
    ]


def _cancel_fields(value: BaseModel) -> list[DisplayField]:
    return [DisplayField("任务", TaskCancelInput.model_validate(value).task_id)]


def shell_task_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            "task_status",
            "查看后台任务",
            "读取 shell 返回的 task_id；可等待最多 30 秒。只查询当前会话的真实任务句柄。",
            TaskStatusInput,
            task_status,
            _status_fields,
            result_kind="execution",
            capabilities=frozenset({"process_execute"}),
            repeatable=True,
        ),
        ToolSpec(
            "task_cancel",
            "取消后台任务",
            "取消 shell 返回且仍在运行的 task_id，并终止其进程树。",
            TaskCancelInput,
            task_cancel,
            _cancel_fields,
            result_kind="control",
            capabilities=frozenset({"process_execute"}),
            execution=serial_profile(effect="mutating"),
        ),
    ]
