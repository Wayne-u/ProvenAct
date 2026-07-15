from __future__ import annotations

from pydantic import BaseModel, Field

from ...runtime.execution.command_executor import CommandExecutor, CommandRequest
from ...runtime.execution.test_detector import TestCandidate, detect_test_candidates
from ...runtime.tool_contracts import (
    DisplayField,
    ToolContext,
    ToolInputError,
    ToolResult,
    ToolSpec,
)
from ...runtime.workspace.paths import Workspace, WorkspacePathError


class RunTestsInput(BaseModel):
    candidate_id: str | None = Field(default=None, max_length=500)
    timeout_seconds: float = Field(default=300, gt=0, le=600)


def _workspace(context: ToolContext) -> Workspace:
    if not context.workspace_root:
        raise ToolInputError("当前运行未配置工作区")
    try:
        return Workspace.open(context.workspace_root)
    except WorkspacePathError as exc:
        raise ToolInputError(str(exc)) from exc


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


async def run_tests(context: ToolContext, value: BaseModel) -> ToolResult:
    params = RunTestsInput.model_validate(value)
    workspace = _workspace(context)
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


def _fields(value: BaseModel) -> list[DisplayField]:
    params = RunTestsInput.model_validate(value)
    return (
        [DisplayField("测试候选", params.candidate_id)] if params.candidate_id else []
    )


def run_tests_tool() -> ToolSpec:
    return ToolSpec(
        "run_tests",
        "运行项目测试",
        (
            "识别并运行 pytest、ctest 或 npm test。存在多个项目或 runner 时先返回候选，"
            "必须用 candidate_id 明确选择；非零退出码会作为结构化测试结果返回。"
        ),
        RunTestsInput,
        run_tests,
        _fields,
        effect="mutating",
        result_kind="execution",
        capabilities=frozenset({"process_execute"}),
        concurrency="workspace",
    )
