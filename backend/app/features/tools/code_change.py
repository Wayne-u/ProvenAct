from __future__ import annotations

from functools import partial
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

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
from ...runtime.workspace.paths import Workspace, WorkspacePathError, read_text_file
from ...runtime.workspace.resources import resource_key
from ..projects.shell_policy import POLICY_RELATIVE_PATH


class EditFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        min_length=1,
        max_length=500,
        description="项目内相对文件路径，或经用户审批的外部绝对文件路径",
    )
    old_text: str = Field(
        default="",
        max_length=2_000_000,
        description="现有文件中必须恰好匹配一次的原文；创建文件或编辑已读取的空文件时留空",
    )
    new_text: str = Field(
        max_length=2_000_000,
        description="替换文本，或新建文件的完整内容",
    )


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
    if not target.exists():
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
                ".provenact/permissions.json 只能通过项目设置修改",
                code="POLICY_DENIED",
                retryable=False,
            )
        target_key = resource_key(edit_workspace.root / path)
        expected_version = context.resource_versions.get(target_key, "")
        target = edit_workspace.root / path
        exists = target.exists()
        if exists and not expected_version:
            raise ToolFailure(
                "修改现有文件前必须先用 read_file 读取该文件",
                code="RESOURCE_NOT_READ",
            )
        if not exists and params.old_text:
            raise ToolFailure(
                f"路径不存在，创建文件时 old_text 必须为空：{params.path}",
                code="PATH_NOT_FOUND",
            )
        operation = "create"
        if exists:
            if params.old_text:
                operation = "replace"
            else:
                current_text, _current_hash = read_text_file(target)
                if current_text.strip():
                    raise ToolFailure(
                        "现有非空文件的 old_text 不能为空；请从最新 read_file 结果复制最小唯一片段"
                    )
                operation = "write"
        result = (
            await apply_workspace_patch(
                edit_workspace,
                [
                    PatchOperation(
                        operation=operation,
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
        "operation": "replace" if result.operation == "write" else result.operation,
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
        DisplayField("目标文件", params.path),
        DisplayField("原文字符", str(len(params.old_text))),
        DisplayField("新文本字符", str(len(params.new_text))),
    ]


def edit_file_tool(workspace: Workspace) -> ToolSpec:
    return ToolSpec(
        "edit_file",
        "编辑文件",
        (
            "创建或精确替换一个 UTF-8 文本文件，只传 path、old_text、new_text。"
            "修改现有文件前必须持有当前分支有效的 read_file 版本凭证；同一分支上一 Run"
            "的凭证仅在文件未变化时继续有效。old_text 必须直接复制自最新读取结果，"
            "统一 CRLF/LF 后恰好匹配一次。新文件或已读取的空文件使用空 old_text。"
            "不支持完整覆盖或模糊匹配，文件版本由运行时校验。项目外绝对路径会"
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
