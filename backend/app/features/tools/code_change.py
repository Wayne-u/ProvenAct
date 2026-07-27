from __future__ import annotations

from functools import partial
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from ...runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolResult,
    ToolSpec,
)
from ...runtime.tools.errors import ToolFailure
from ...runtime.workspace.authorized_paths import bind_edit_paths
from ...runtime.workspace.patcher import PatchOperation, apply_workspace_patch
from ...runtime.workspace.paths import Workspace, WorkspacePathError
from ..projects.shell_policy import POLICY_RELATIVE_PATH


class EditFileInput(BaseModel):
    operation: Literal["create", "overwrite", "replace"] = Field(
        description="create 创建；overwrite 完整覆盖；replace 精确替换",
    )
    path: str = Field(
        min_length=1,
        max_length=500,
        description="项目内相对文件路径，或经用户审批的外部绝对文件路径",
    )
    old_text: str = Field(
        default="",
        max_length=2_000_000,
        description="replace 时为忽略 CRLF/LF 差异后必须恰好匹配一次的原文；其他操作省略",
    )
    new_text: str = Field(
        max_length=2_000_000,
        description="replace 的替换文本，或 create/overwrite 的完整文件内容",
    )
    sha256: str = Field(
        default="",
        pattern=r"^(?:[0-9a-f]{64})?$",
        description="overwrite/replace 原样传 read_file 或成功 edit_file 返回的 sha256；create 省略",
    )

    @model_validator(mode="after")
    def validate_operation(self) -> "EditFileInput":
        if self.operation == "replace":
            if not self.old_text:
                raise ValueError("replace.old_text 不能为空")
            if len(self.sha256) != 64:
                raise ValueError("replace.sha256 必须是最近工具结果返回的 sha256")
        elif self.operation == "overwrite":
            if self.old_text:
                raise ValueError("overwrite.old_text 必须为空字符串")
            if len(self.sha256) != 64:
                raise ValueError("overwrite.sha256 必须是最近工具结果返回的 sha256")
        elif self.old_text or self.sha256:
            raise ValueError("create 的 old_text 和 sha256 必须为空字符串")
        return self


async def edit_file(workspace: Workspace, context: ToolContext, value: BaseModel) -> ToolResult:
    params = EditFileInput.model_validate(value)
    try:
        edit_workspace, paths, display_paths = bind_edit_paths(
            workspace,
            context,
            [params.path],
        )
        path = paths[0]
        if path.casefold() == POLICY_RELATIVE_PATH.casefold():
            raise ToolFailure(
                ".my-rag/permissions.json 只能通过项目设置修改",
                code="POLICY_DENIED",
                retryable=False,
            )
        result = (
            await apply_workspace_patch(
                edit_workspace,
                [
                    PatchOperation(
                        operation=(
                            "write" if params.operation == "overwrite" else params.operation
                        ),
                        path=path,
                        new_text=params.new_text,
                        old_text=params.old_text,
                        expected_sha256=params.sha256,
                    )
                ],
            )
        )[0]
    except WorkspacePathError as exc:
        raise ToolFailure(str(exc)) from exc
    file = {
        "path": display_paths.get(result.path.casefold(), result.path),
        "operation": "overwrite" if result.operation == "write" else result.operation,
        "diff": result.diff,
        "additions": result.additions,
        "deletions": result.deletions,
        "sha256": result.sha256,
    }
    model_file = dict(file)
    model_file["diff"] = result.diff[:400_000]
    model_file["diff_truncated"] = len(model_file["diff"]) < len(result.diff)
    additions = result.additions
    deletions = result.deletions
    files = [file]
    data = {"files": files, "additions": additions, "deletions": deletions}
    return ToolResult(
        data,
        f"已更新 {file['path']}（+{additions}/-{deletions}）",
        [
            DisplayField("变更文件", file["path"]),
            DisplayField("增删行", f"+{additions}/-{deletions}"),
        ],
        model_payload={**data, "files": [model_file]},
        context_key="workspace:edit",
        workspace_changes=(file["path"],),
    )


def _fields(value: BaseModel) -> list[DisplayField]:
    params = EditFileInput.model_validate(value)
    return [
        DisplayField("操作", params.operation),
        DisplayField("目标文件", params.path),
        DisplayField("原文字符", str(len(params.old_text))),
        DisplayField("新文本字符", str(len(params.new_text))),
    ]


def edit_file_tool(workspace: Workspace) -> ToolSpec:
    return ToolSpec(
        "edit_file",
        "编辑文件",
        (
            "创建、完整覆盖或精确替换一个 UTF-8 文本文件。顶层直接传字段，不使用 operations 数组。"
            "replace 使用最近一次 read_file 或成功 edit_file 返回的当前 sha256，old_text "
            "必须直接复制自该次工具结果，并只包含能唯一定位的最小片段；不要提交跨越大段注释或"
            "已修改区域的旧文本。统一 CRLF/LF 后必须恰好匹配一次，写回保留原换行；"
            "Shell 读取不返回可用于编辑的 sha256。overwrite 使用当前 sha256；create 不传 "
            "old_text 和 sha256。create 会自动创建缺失的父目录。"
            "项目外绝对路径会"
            "暂停等待用户按路径批准，同一次调用不能混合项目内与外部路径。"
        ),
        EditFileInput,
        partial(edit_file, workspace),
        _fields,
        effect="mutating",
        result_kind="file_change",
        capabilities=frozenset({"workspace_write"}),
        concurrency="workspace",
    )
