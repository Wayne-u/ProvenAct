from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from ...runtime.execution.command_executor import CommandExecutor, CommandRequest
from ...runtime.tool_contracts import (
    DisplayField,
    ToolContext,
    ToolInputError,
    ToolResult,
    ToolSpec,
)
from ...runtime.workspace.paths import Workspace, WorkspacePathError


class ExecuteCommandInput(BaseModel):
    argv: list[str] = Field(min_length=1, max_length=100)
    cwd: str = Field(default=".", min_length=1, max_length=500)
    timeout_seconds: float = Field(default=120, gt=0, le=600)

    @field_validator("argv")
    @classmethod
    def validate_argv(cls, value: list[str]) -> list[str]:
        if any(not item or len(item) > 2_000 or "\x00" in item for item in value):
            raise ValueError("argv 项不能为空、过长或包含空字符")
        return value


def _workspace(context: ToolContext) -> Workspace:
    if not context.workspace_root:
        raise ToolInputError("当前运行未配置工作区")
    try:
        return Workspace.open(context.workspace_root)
    except WorkspacePathError as exc:
        raise ToolInputError(str(exc)) from exc


async def execute_command(context: ToolContext, value: BaseModel) -> ToolResult:
    params = ExecuteCommandInput.model_validate(value)
    workspace = _workspace(context)
    try:
        cwd = workspace.resolve(params.cwd)
    except WorkspacePathError as exc:
        raise ToolInputError(str(exc)) from exc
    if not cwd.is_dir():
        raise ToolInputError("命令 cwd 不是目录")
    try:
        result = await CommandExecutor().run(
            CommandRequest(
                tuple(params.argv),
                cwd,
                timeout_seconds=params.timeout_seconds,
                max_output_bytes=2 * 1024 * 1024,
                exclusive=True,
                lock_root=workspace.root,
            )
        )
    except FileNotFoundError as exc:
        raise ToolInputError(f"程序不可用：{params.argv[0]}") from exc
    data = {
        "argv": params.argv,
        "cwd": params.cwd,
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "elapsed_ms": result.elapsed_ms,
        "timed_out": result.timed_out,
        "truncated": result.truncated,
    }
    return ToolResult(
        data,
        "命令执行超时" if result.timed_out else f"命令退出码 {result.exit_code}",
        [
            DisplayField("命令", params.argv),
            DisplayField("工作目录", params.cwd),
            DisplayField("退出码", str(result.exit_code)),
        ],
        model_payload=data,
        context_key="workspace:command",
    )


def _fields(value: BaseModel) -> list[DisplayField]:
    params = ExecuteCommandInput.model_validate(value)
    return [DisplayField("命令", params.argv), DisplayField("工作目录", params.cwd)]


def execute_command_tool() -> ToolSpec:
    return ToolSpec(
        "execute_command",
        "执行受限命令",
        (
            "固定在工作区内以 argv 执行单个程序，仅当 inspect_repository、search_code、"
            "read_file、git_diff、apply_patch 和 run_tests 无法完成任务时使用。"
            "不得传入 Shell 命令字符串；高风险命令会暂停等待用户批准。"
        ),
        ExecuteCommandInput,
        execute_command,
        _fields,
        effect="mutating",
        result_kind="execution",
        capabilities=frozenset({"process_execute"}),
        concurrency="workspace",
    )
