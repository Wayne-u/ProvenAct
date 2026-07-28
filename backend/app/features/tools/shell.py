from __future__ import annotations

from functools import partial
import re
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, ValidationError, field_validator

from ...runtime.execution.powershell_analyzer import normalized_shell_command
from ...runtime.execution.powershell_effects import is_strictly_read_only
from ...runtime.execution.shell_models import ShellPlan
from ...runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolResult,
    ToolSpec,
)
from ...runtime.tools.execution_profile import (
    ToolExecutionProfile,
    workspace_read_profile,
    workspace_write_profile,
)
from ...runtime.workspace.paths import Workspace
from ..tasks.registry import task_registry
from .shell_tasks import start_join_shell_task, start_shell_task

if TYPE_CHECKING:
    from ...runtime.tools.mutations import MutationRecorder


_UNQUOTED_VIRTUAL_PATH = re.compile(
    r"(?<![\w'\"`])@(?:skill|workspace)/(?:[^\s|;&]*)",
    re.IGNORECASE,
)


class ShellInput(BaseModel):
    command: str = Field(min_length=1, max_length=100_000)
    cwd: str = Field(default=".", min_length=1, max_length=500)
    timeout_seconds: int | None = Field(default=None, ge=1)
    background: bool = Field(
        default=False,
        description=(
            "仅用于显式项目常驻服务，立即返回 task_id；不要用于只是执行较久的普通命令。"
            "必须用 task_status 检查状态或用 task_cancel 终止"
        ),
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
    mutation_recorder: "MutationRecorder | None" = None,
) -> ToolResult:
    params = ShellInput.model_validate(value)
    plan = _validated_plan(params, context.preflight)
    if not context.call_id:
        raise RuntimeError("Shell 调用缺少产物标识")
    if params.background:
        task_id = await start_shell_task(
            workspace,
            context,
            plan,
            params.timeout_seconds,
        )
        state = await task_registry.read(context.run_id, task_id)
        data = {
            "task_id": task_id,
            "status": state["status"],
            "kind": "detached_service",
            "pid": state["result"].get("pid"),
            "workspace_lock": "released_after_spawn",
            "run_rollback": "excluded",
            "shell_version": plan.shell_version,
        }
        return ToolResult(
            data,
            "Shell 后台任务已创建",
            [
                DisplayField("任务", task_id),
                DisplayField("状态", state["status"]),
            ],
            model_payload=data,
            context_key=f"runtime:task:{task_id}:{state['status']}",
        )

    task_id, state = await start_join_shell_task(
        workspace,
        context,
        plan,
        params.timeout_seconds,
        mutation_recorder,
    )
    if state["status"] in {"queued", "running"}:
        data = {
            "task_id": task_id,
            "status": state["status"],
            "kind": "shell_join",
            "join_required": True,
            "shell_version": plan.shell_version,
        }
        return ToolResult(
            data,
            "Shell 命令仍在运行，已转为等待任务",
            [
                DisplayField("任务", task_id),
                DisplayField("状态", state["status"]),
            ],
            model_payload=data,
            context_key=f"runtime:task:{task_id}:{state['status']}",
        )
    data = dict(state["result"])
    data["task_id"] = task_id
    summary = state["error"] or f"Shell 命令退出码 {data.get('exit_code', -1)}"
    return ToolResult(
        data,
        summary,
        [
            DisplayField("Shell", f"PowerShell {plan.shell_version}"),
            DisplayField("命令", plan.command),
            DisplayField("工作目录", plan.cwd),
            DisplayField("退出码", str(data.get("exit_code", -1))),
            DisplayField("耗时", f"{int(data.get('elapsed_ms', 0)) / 1000:.1f} 秒"),
        ],
        model_payload=data,
        context_key=f"workspace:shell:{plan.plan_sha256}",
        artifact_path=str(data.get("artifact_path") or ""),
        is_error=state["status"] != "succeeded",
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
    return ToolExecutionProfile(
        effect=profile.effect,
        access=profile.access,
        workspace_root=profile.workspace_root,
        paths=profile.paths,
        batchable=profile.batchable,
        access_lock="handler",
        mutation_audit="handler",
    )


def _fields(value: BaseModel) -> list[DisplayField]:
    params = ShellInput.model_validate(value)
    return [
        DisplayField("命令", params.command),
        DisplayField("工作目录", params.cwd),
        DisplayField(
            "超时",
            f"{params.timeout_seconds} 秒" if params.timeout_seconds else "无限制",
        ),
        DisplayField("后台运行", "是" if params.background else "否"),
    ]


def shell_tool(
    workspace: Workspace,
    mutation_recorder: "MutationRecorder | None" = None,
) -> ToolSpec:
    return ToolSpec(
        "shell",
        "运行 Shell 命令",
        (
            "在项目目录内以非交互 PowerShell 7 运行命令；不要生成 Bash heredoc、/dev/null、"
            "ls -la 或 /workspace 语法。省略 timeout_seconds 表示不限制进程总时长。"
            "background=true 仅用于显式项目常驻服务，使用返回的 task_id 查询或取消；不要把"
            "只是执行较久的普通命令设为后台。返回真实退出码和输出尾部，"
            "完整输出保存为日志；退出码 0 仍需核对业务结果。源码修改必须使用 edit_file。"
            "@skill/ 和 @workspace/ 是工具虚拟路径，不能直接交给 Shell。工作区外访问、"
            "不透明命令和权限规则可能需要批准。"
        ),
        ShellInput,
        partial(run_shell, workspace, mutation_recorder=mutation_recorder),
        _fields,
        execution=ToolExecutionProfile(
            effect="mutating",
            access_lock="handler",
            mutation_audit="handler",
        ),
        execution_resolver=partial(_shell_execution, workspace),
        result_kind="execution",
        capabilities=frozenset({"process_execute"}),
    )
