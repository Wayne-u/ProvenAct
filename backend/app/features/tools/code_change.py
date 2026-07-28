from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolResult,
    ToolSpec,
)
from ...runtime.tools.errors import ToolFailure
from ...runtime.tools.execution_profile import (
    ToolExecutionProfile,
    path_write_profile,
)
from ...runtime.workspace.authorized_paths import bind_edit_paths
from ...runtime.workspace.patcher import PatchOperation, apply_workspace_patch
from ...runtime.workspace.paths import Workspace, WorkspacePathError
from ...runtime.workspace.resources import resource_key
from ..projects.shell_policy import POLICY_RELATIVE_PATH


class EditFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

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
    @model_validator(mode="after")
    def validate_operation(self) -> "EditFileInput":
        if self.operation == "replace":
            if not self.old_text:
                raise ValueError("replace.old_text 不能为空")
        elif self.operation == "overwrite":
            if self.old_text:
                raise ValueError("overwrite.old_text 必须为空字符串")
        elif self.old_text:
            raise ValueError("create.old_text 必须为空字符串")
        return self


def _edit_execution(
    workspace: Workspace,
    value: BaseModel,
    _preflight: dict,
):
    params = EditFileInput.model_validate(value)
    requested = Path(params.path).expanduser()
    if requested.is_absolute():
        target = requested.resolve(strict=False)
        root = target.parent
        while not root.exists() and root != root.parent:
            root = root.parent
    else:
        relative = workspace.validate_relative(params.path)
        root = workspace.root
        target = (root / relative).resolve(strict=False)
    paths = [target]
    if params.operation == "create":
        paths.append(target.parent)
    return path_write_profile(root, *paths)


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
        target_key = resource_key(edit_workspace.root / path)
        expected_version = context.resource_versions.get(target_key, "")
        if params.operation != "create" and not expected_version:
            raise ToolFailure(
                "修改现有文件前必须先用 read_file 读取该文件",
                code="RESOURCE_NOT_READ",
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
                        expected_sha256=expected_version,
                    )
                ],
            )
        )[0]
    except WorkspacePathError as exc:
        if str(exc).startswith("文件版本已变化"):
            changed_path = display_paths.get(path.casefold(), path)
            raise ToolFailure(
                str(exc),
                code="RESOURCE_CHANGED",
                details={"changed_paths": [changed_path]},
            ) from exc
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
    model_file.pop("sha256")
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
        workspace_mutations=(result.mutation,),
        resource_versions={target_key: result.sha256},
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
            "修改现有文件前必须先 read_file；运行时自动校验文件版本。replace 的 old_text "
            "必须直接复制自最新读取结果，并只包含能唯一定位的最小片段；不要提交跨越大段注释或"
            "已修改区域的旧文本。统一 CRLF/LF 后必须恰好匹配一次，写回保留原换行；"
            "Shell 读取不能建立编辑版本。create 不传 old_text，会自动创建缺失的父目录。"
            "项目外绝对路径会"
            "暂停等待用户按路径批准，同一次调用不能混合项目内与外部路径。"
        ),
        EditFileInput,
        partial(edit_file, workspace),
        _fields,
        execution=ToolExecutionProfile(effect="mutating"),
        execution_resolver=partial(_edit_execution, workspace),
        result_kind="file_change",
        capabilities=frozenset({"workspace_write"}),
    )
