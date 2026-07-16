from __future__ import annotations

from functools import partial
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from ...runtime.execution.command_executor import CommandExecutor, CommandRequest
from ...runtime.execution.python_runtime import python_executable
from ...runtime.execution.test_detector import TestCandidate, detect_test_candidates
from ...runtime.tool_contracts import (
    DisplayField,
    ToolContext,
    ToolInputError,
    ToolResult,
    ToolSpec,
)
from ...runtime.workspace.paths import Workspace, WorkspacePathError
from .command_safety import command_path_targets, contains_sensitive_argument


class RunTestsInput(BaseModel):
    candidate_id: str | None = Field(default=None, max_length=500)
    timeout_seconds: float = Field(default=300, gt=0, le=600)


class RunPythonInput(BaseModel):
    path: str = Field(min_length=1, max_length=500)
    args: list[str] = Field(default_factory=list, max_length=100)
    cwd: str = Field(default=".", min_length=1, max_length=500)
    timeout_seconds: float = Field(default=120, gt=0, le=600)

    @field_validator("args")
    @classmethod
    def validate_args(cls, value: list[str]) -> list[str]:
        if any(len(item) > 2_000 or "\x00" in item for item in value):
            raise ValueError("Python 参数过长或包含空字符")
        return value


def _select_candidate(
    candidates: list[TestCandidate], candidate_id: str | None
) -> TestCandidate | None:
    if candidate_id:
        selected = next(
            (item for item in candidates if item.candidate_id == candidate_id), None
        )
        if not selected:
            raise ToolInputError("指定的测试候选不存在，请重新检查候选列表")
        return selected
    return candidates[0] if len(candidates) == 1 else None


async def run_tests(
    workspace: Workspace, _context: ToolContext, value: BaseModel
) -> ToolResult:
    params = RunTestsInput.model_validate(value)
    candidates = detect_test_candidates(workspace)
    if not candidates:
        raise ToolInputError("未识别到 pytest、ctest 或 npm test 配置")
    selected = _select_candidate(candidates, params.candidate_id)
    if not selected:
        data = {
            "status": "selection_required",
            "candidates": [item.model_dump() for item in candidates],
        }
        return ToolResult(
            data,
            f"识别到 {len(candidates)} 个测试候选，需要明确 candidate_id",
            [DisplayField("测试候选", [item.candidate_id for item in candidates])],
            model_payload=data,
            context_key="workspace:test_candidates",
        )
    try:
        result = await CommandExecutor().run(
            CommandRequest(
                selected.argv,
                selected.cwd,
                timeout_seconds=params.timeout_seconds,
                max_output_bytes=2 * 1024 * 1024,
                exclusive=True,
                lock_root=workspace.root,
            )
        )
    except FileNotFoundError as exc:
        raise ToolInputError(f"测试 runner 不可用：{selected.runner}") from exc
    data = {
        "status": "timed_out" if result.timed_out else "completed",
        "candidate": selected.model_dump(),
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "elapsed_ms": result.elapsed_ms,
        "timed_out": result.timed_out,
        "truncated": result.truncated,
    }
    return ToolResult(
        data,
        (
            f"{selected.runner} 测试超时"
            if result.timed_out
            else f"{selected.runner} 测试退出码 {result.exit_code}"
        ),
        [
            DisplayField("测试候选", selected.candidate_id),
            DisplayField("退出码", str(result.exit_code)),
        ],
        model_payload=data,
        context_key=f"workspace:tests:{selected.candidate_id}",
    )


async def run_python(
    workspace: Workspace, _context: ToolContext, value: BaseModel
) -> ToolResult:
    params = RunPythonInput.model_validate(value)
    try:
        script = workspace.resolve(params.path, require_file=True)
        cwd = workspace.resolve(params.cwd)
    except WorkspacePathError as exc:
        raise ToolInputError(str(exc)) from exc
    if script.suffix.casefold() != ".py":
        raise ToolInputError("run_python 只允许运行工作区内的 .py 文件")
    if not cwd.is_dir():
        raise ToolInputError("Python 工作目录不是目录")
    if contains_sensitive_argument(["python", *params.args]):
        raise ToolInputError("凭据和认证参数不能通过 run_python 传递")
    if any(".." in Path(item.split("=", 1)[-1]).parts for item in params.args):
        raise ToolInputError("Python 参数不能引用工作区外路径")
    _targets, outside, sensitive, _path_operands = command_path_targets(
        workspace, cwd, [params.path, *params.args]
    )
    if sensitive:
        raise ToolInputError("Python 参数不能引用敏感路径")
    if outside:
        raise ToolInputError("Python 参数不能引用工作区外路径")
    relative_path = workspace.relative(script)
    relative_cwd = workspace.relative(cwd) or "."
    executable = python_executable(cwd)
    try:
        result = await CommandExecutor().run(
            CommandRequest(
                (executable, str(script), *params.args),
                cwd,
                timeout_seconds=params.timeout_seconds,
                max_output_bytes=2 * 1024 * 1024,
                exclusive=True,
                lock_root=workspace.root,
            )
        )
    except FileNotFoundError as exc:
        raise ToolInputError("Python 解释器不可用") from exc
    data = {
        "status": "timed_out" if result.timed_out else "completed",
        "path": relative_path,
        "args": params.args,
        "cwd": relative_cwd,
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "elapsed_ms": result.elapsed_ms,
        "timed_out": result.timed_out,
        "truncated": result.truncated,
    }
    return ToolResult(
        data,
        "Python 运行超时" if result.timed_out else f"Python 退出码 {result.exit_code}",
        [
            DisplayField("Python 文件", relative_path),
            DisplayField("工作目录", relative_cwd),
            DisplayField("退出码", str(result.exit_code)),
        ],
        model_payload=data,
        context_key=f"workspace:python:{relative_path}",
    )


def _test_fields(value: BaseModel) -> list[DisplayField]:
    params = RunTestsInput.model_validate(value)
    return (
        [DisplayField("测试候选", params.candidate_id)] if params.candidate_id else []
    )


def _python_fields(value: BaseModel) -> list[DisplayField]:
    params = RunPythonInput.model_validate(value)
    fields = [
        DisplayField("Python 文件", params.path),
        DisplayField("工作目录", params.cwd),
    ]
    if params.args:
        fields.append(DisplayField("参数", params.args))
    return fields


def run_tests_tool(workspace: Workspace) -> ToolSpec:
    return ToolSpec(
        "run_tests",
        "运行项目测试",
        (
            "识别并运行 pytest、ctest 或 npm test。存在多个项目或 runner 时先返回候选，"
            "必须用 candidate_id 明确选择；非零退出码会作为结构化测试结果返回。"
        ),
        RunTestsInput,
        partial(run_tests, workspace),
        _test_fields,
        effect="mutating",
        result_kind="execution",
        capabilities=frozenset({"process_execute"}),
        concurrency="workspace",
    )


def run_python_tool(workspace: Workspace) -> ToolSpec:
    return ToolSpec(
        "run_python",
        "运行 Python 文件",
        (
            "运行工作区内已有的 Python 文件并返回 stdout、stderr 和退出码。"
            "用户要求运行代码、查看示例输出或计算结果时使用；运行项目测试应使用 run_tests。"
            "path 和 cwd 必须是工作区内相对路径，不接受代码字符串或解释器参数。"
        ),
        RunPythonInput,
        partial(run_python, workspace),
        _python_fields,
        effect="mutating",
        result_kind="execution",
        capabilities=frozenset({"process_execute"}),
        concurrency="workspace",
    )
