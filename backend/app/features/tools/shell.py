from __future__ import annotations

from functools import partial
import re

from pydantic import BaseModel, Field, ValidationError, field_validator

from ...runtime.execution.powershell_analyzer import normalized_shell_command
from ...runtime.execution.powershell_effects import is_strictly_read_only
from ...runtime.execution.shell_executor import PowerShellExecutor
from ...runtime.execution.shell_models import ShellPlan
from ...runtime.execution.shell_output import ShellOutputCapture
from ...runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolResult,
    ToolSpec,
)
from ...runtime.tools.errors import ToolFailure
from ...runtime.tools.execution_profile import (
    ToolExecutionProfile,
    workspace_read_profile,
    workspace_write_profile,
)
from ...runtime.workspace.paths import Workspace
from .shell_tasks import shell_result_data, start_shell_task


_UNQUOTED_VIRTUAL_PATH = re.compile(
    r"(?<![\w'\"`])@(?:skill|workspace)/(?:[^\s|;&]*)",
    re.IGNORECASE,
)


class ShellInput(BaseModel):
    command: str = Field(min_length=1, max_length=100_000)
    cwd: str = Field(default=".", min_length=1, max_length=500)
    timeout_seconds: int = Field(default=120, ge=1, le=600)
    background: bool = Field(
        default=False,
        description="长任务设为 true，立即返回 task_id；随后使用 task_status",
    )

    @field_validator("command")
    @classmethod
    def reject_virtual_tool_paths(cls, value: str) -> str:
        if _UNQUOTED_VIRTUAL_PATH.search(value):
            raise ValueError(
                "Shell 不解析 @skill/ 或 @workspace/ 虚拟路径；"
                "Skill 文件使用 read_file，Skill 脚本使用 run_skill_script，"
                "项目文件使用实际工作区相对路径"
            )
        return value

    @field_validator("cwd")
    @classmethod
    def reject_virtual_working_directory(cls, value: str) -> str:
        if value.casefold().startswith(("@skill/", "@workspace/")):
            raise ValueError("Shell 工作目录必须使用实际工作区相对路径")
        return value


async def run_shell(
    workspace: Workspace,
    context: ToolContext,
    value: BaseModel,
) -> ToolResult:
    params = ShellInput.model_validate(value)
    plan = _validated_plan(params, context.preflight)
    if not context.call_id:
        raise RuntimeError("Shell 调用缺少产物标识")
    if params.background:
        task_id = start_shell_task(
            workspace,
            context,
            plan,
            params.timeout_seconds,
        )
        data = {
            "task_id": task_id,
            "status": "queued",
            "kind": "shell",
            "shell_version": plan.shell_version,
        }
        return ToolResult(
            data,
            "Shell 后台任务已创建",
            [
                DisplayField("任务", task_id),
                DisplayField("状态", "queued"),
            ],
            model_payload=data,
            context_key=f"runtime:task:{task_id}:queued",
        )

    async with ShellOutputCapture(
        context.run_id,
        context.call_id,
        progress_sink=context.report_progress if context.progress_sink else None,
    ) as capture:
        try:
            result = await PowerShellExecutor().run(
                workspace,
                plan,
                timeout_seconds=params.timeout_seconds,
                output_sink=capture.write,
            )
        except ValueError as exc:
            raise ToolFailure(str(exc)) from exc
        artifact_path = capture.artifact_path

    data = shell_result_data(result, plan, artifact_path)
    summary = "Shell 命令执行超时" if result.timed_out else f"Shell 命令退出码 {result.exit_code}"
    return ToolResult(
        data,
        summary,
        [
            DisplayField("Shell", f"PowerShell {plan.shell_version}"),
            DisplayField("命令", result.command),
            DisplayField("工作目录", plan.cwd),
            DisplayField("退出码", str(result.exit_code)),
            DisplayField("耗时", f"{result.elapsed_ms / 1000:.1f} 秒"),
        ],
        model_payload=data,
        context_key=f"workspace:shell:{plan.plan_sha256}",
        artifact_path=artifact_path,
        is_error=result.timed_out or result.exit_code != 0,
    )


def _validated_plan(params: ShellInput, preflight: dict) -> ShellPlan:
    raw_plan = preflight.get("shell_plan")
    if not isinstance(raw_plan, dict):
        raise RuntimeError("Shell 缺少已验证的 preflight 计划")
    try:
        plan = ShellPlan.model_validate(raw_plan)
    except ValidationError as exc:
        raise RuntimeError("Shell preflight 计划无效") from exc
    if plan.command != normalized_shell_command(params.command):
        raise RuntimeError("Shell 命令与 preflight 计划不一致")
    return plan


def _shell_execution(workspace: Workspace, value: BaseModel, preflight: dict):
    params = ShellInput.model_validate(value)
    plan = _validated_plan(params, preflight)
    profile = (
        workspace_read_profile(workspace.root)
        if is_strictly_read_only(plan)
        else workspace_write_profile(workspace.root)
    )
    if not params.background:
        return profile
    return ToolExecutionProfile(effect=profile.effect)


def _fields(value: BaseModel) -> list[DisplayField]:
    params = ShellInput.model_validate(value)
    return [
        DisplayField("命令", params.command),
        DisplayField("工作目录", params.cwd),
        DisplayField("超时", f"{params.timeout_seconds} 秒"),
        DisplayField("后台运行", "是" if params.background else "否"),
    ]


def shell_tool(workspace: Workspace) -> ToolSpec:
    return ToolSpec(
        "shell",
        "运行 Shell 命令",
        (
            "在项目目录内以非交互 PowerShell 7 运行命令。长任务设置 background=true，"
            "使用返回的 task_id 调用 task_status，不要猜测句柄。支持管道、重定向和多个"
            "顺序命令；依赖前一步成功时使用 &&，丢弃输出使用 $null，不要使用 /dev/null、"
            "ls -la 或 /workspace。返回真实退出码和输出尾部，完整输出保存为日志。退出码 0 只表示"
            "进程成功，仍须根据用户目标核对输出的业务正确性。源码修改必须使用 edit_file，"
            "不得通过本工具写文件。@skill/ 和 @workspace/ 是其他工具的虚拟路径，不能用于"
            "Shell；Skill 文件使用 read_file，Skill 脚本使用 run_skill_script。不要用分号把"
            "含循环或条件的多行 Python 强行压成 python -c 单行命令。工作区外访问、"
            "自动审核无法证明安全的不透明命令和重复循环可能暂停等待用户批准。"
        ),
        ShellInput,
        partial(run_shell, workspace),
        _fields,
        execution=ToolExecutionProfile(effect="mutating"),
        execution_resolver=partial(_shell_execution, workspace),
        result_kind="execution",
        capabilities=frozenset({"process_execute"}),
    )
