from __future__ import annotations

from functools import partial
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from ...runtime.tool_contracts import (
    DisplayField,
    ToolContext,
    ToolInputError,
    ToolResult,
    ToolSpec,
)
from ...runtime.workspace.patcher import PatchOperation, apply_workspace_patch
from ...runtime.workspace.paths import Workspace, WorkspacePathError
from ..projects.shell_policy import POLICY_RELATIVE_PATH


class ReplaceOperation(BaseModel):
    operation: Literal["replace"]
    path: str = Field(min_length=1, max_length=500)
    old_text: str = Field(min_length=1, max_length=2_000_000)
    new_text: str = Field(max_length=2_000_000)
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CreateOperation(BaseModel):
    operation: Literal["create"]
    path: str = Field(min_length=1, max_length=500)
    new_text: str = Field(max_length=2_000_000)


class ApplyPatchInput(BaseModel):
    operations: list[
        Annotated[ReplaceOperation | CreateOperation, Field(discriminator="operation")]
    ] = Field(min_length=1, max_length=30)


async def apply_patch(
    workspace: Workspace, _context: ToolContext, value: BaseModel
) -> ToolResult:
    params = ApplyPatchInput.model_validate(value)
    try:
        changes_policy = any(
            workspace.validate_relative(item.path).casefold()
            == POLICY_RELATIVE_PATH.casefold()
            for item in params.operations
        )
    except WorkspacePathError as exc:
        raise ToolInputError(str(exc)) from exc
    if changes_policy:
        raise ToolInputError(".my-rag/permissions.json 只能通过项目设置修改")
    operations = [
        PatchOperation(
            operation=item.operation,
            path=item.path,
            new_text=item.new_text,
            old_text=item.old_text if isinstance(item, ReplaceOperation) else "",
            expected_sha256=(
                item.expected_sha256 if isinstance(item, ReplaceOperation) else ""
            ),
        )
        for item in params.operations
    ]
    try:
        results = await apply_workspace_patch(workspace, operations)
    except WorkspacePathError as exc:
        raise ToolInputError(str(exc)) from exc
    files = [
        {
            "path": item.path,
            "operation": item.operation,
            "diff": item.diff,
            "additions": item.additions,
            "deletions": item.deletions,
            "sha256": item.sha256,
        }
        for item in results
    ]
    additions = sum(item.additions for item in results)
    deletions = sum(item.deletions for item in results)
    data = {"files": files, "additions": additions, "deletions": deletions}
    remaining_diff_chars = 400_000
    model_files = []
    for item in files:
        visible = dict(item)
        visible["diff"] = item["diff"][: max(0, remaining_diff_chars)]
        visible["diff_truncated"] = len(visible["diff"]) < len(item["diff"])
        remaining_diff_chars -= len(visible["diff"])
        model_files.append(visible)
    model_payload = {
        "files": model_files,
        "additions": additions,
        "deletions": deletions,
    }
    return ToolResult(
        data,
        f"已原子更新 {len(files)} 个文件（+{additions}/-{deletions}）",
        [
            DisplayField("变更文件", [item.path for item in results]),
            DisplayField("增删行", f"+{additions}/-{deletions}"),
        ],
        model_payload=model_payload,
        context_key="workspace:patch",
    )


def _fields(value: BaseModel) -> list[DisplayField]:
    params = ApplyPatchInput.model_validate(value)
    return [DisplayField("目标文件", [item.path for item in params.operations])]


def apply_patch_tool(workspace: Workspace) -> ToolSpec:
    return ToolSpec(
        "apply_patch",
        "应用代码补丁",
        (
            "以一个原子事务精确替换或创建 UTF-8 文本文件。replace 必须提供 read_file 返回的"
            "当前 sha256，old_text 必须恰好匹配一次；任一步失败则不保留本次任何变更。"
        ),
        ApplyPatchInput,
        partial(apply_patch, workspace),
        _fields,
        effect="mutating",
        result_kind="file_change",
        capabilities=frozenset({"workspace_write"}),
        concurrency="workspace",
    )
