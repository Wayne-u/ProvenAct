from __future__ import annotations

from functools import partial
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from ...runtime.tool_contracts import (
    DisplayField,
    ToolContext,
    ToolInputError,
    ToolResult,
    ToolSpec,
)
from ...runtime.workspace.authorized_paths import bind_edit_paths
from ...runtime.workspace.patcher import PatchOperation, apply_workspace_patch
from ...runtime.workspace.paths import Workspace, WorkspacePathError, read_text_file
from ..projects.shell_policy import POLICY_RELATIVE_PATH


class EditOperationInput(BaseModel):
    operation: Literal["create", "overwrite", "replace"] = Field(
        description="create 创建；overwrite 完整覆盖；replace 精确替换",
    )
    path: str = Field(
        min_length=1,
        max_length=500,
        description="项目内相对文件路径，或经用户审批的外部绝对文件路径",
    )
    old_text: str = Field(
        max_length=2_000_000,
        description="replace 时为必须恰好匹配一次的原文；其他操作传空字符串",
    )
    new_text: str = Field(
        max_length=2_000_000,
        description="replace 的替换文本，或 create/overwrite 的完整文件内容",
    )
    expected_sha256: str = Field(
        pattern=r"^(?:[0-9a-f]{64})?$",
        description="overwrite/replace 传 read_file 返回的 sha256；create 传空字符串",
    )

    @model_validator(mode="after")
    def validate_operation(self) -> "EditOperationInput":
        if self.operation == "replace":
            if not self.old_text:
                raise ValueError("replace.old_text 不能为空")
            if len(self.expected_sha256) != 64:
                raise ValueError("replace.expected_sha256 必须是 read_file 返回的 sha256")
        elif self.operation == "overwrite":
            if self.old_text:
                raise ValueError("overwrite.old_text 必须为空字符串")
            if len(self.expected_sha256) != 64:
                raise ValueError("overwrite.expected_sha256 必须是 read_file 返回的 sha256")
        elif self.old_text or self.expected_sha256:
            raise ValueError("create 的 old_text 和 expected_sha256 必须为空字符串")
        return self


class EditFileInput(BaseModel):
    operations: list[EditOperationInput] = Field(min_length=1, max_length=30)

    @classmethod
    def model_json_schema(cls, *args: Any, **kwargs: Any) -> dict[str, Any]:
        schema = super().model_json_schema(*args, **kwargs)
        operation_schema = schema.pop("$defs")["EditOperationInput"]
        schema["properties"]["operations"]["items"] = operation_schema
        return schema


def _patch_operations(
    workspace: Workspace,
    items: list[EditOperationInput],
) -> list[PatchOperation]:
    grouped: dict[str, list[EditOperationInput]] = {}
    for item in items:
        path = workspace.validate_relative(item.path)
        grouped.setdefault(path.casefold(), []).append(item)

    operations = []
    for group in grouped.values():
        first = group[0]
        if len(group) == 1:
            operations.append(
                PatchOperation(
                    operation=(
                        "write" if first.operation == "overwrite" else first.operation
                    ),
                    path=first.path,
                    new_text=first.new_text,
                    old_text=first.old_text,
                    expected_sha256=first.expected_sha256,
                )
            )
            continue
        if any(item.operation != "replace" for item in group):
            raise WorkspacePathError("同一次 edit_file 不能重复创建、覆盖或混合修改同一文件")
        expected_sha256 = first.expected_sha256
        if any(item.expected_sha256 != expected_sha256 for item in group):
            raise WorkspacePathError(f"同一文件的 expected_sha256 不一致：{first.path}")
        original, current_sha256 = read_text_file(
            workspace.resolve(first.path, require_file=True)
        )
        if current_sha256 != expected_sha256:
            raise WorkspacePathError(f"文件哈希已变化：{first.path}")
        updated = original
        for item in group:
            matches = updated.count(item.old_text)
            if matches != 1:
                raise WorkspacePathError(
                    f"old_text 必须恰好匹配一次：{item.path}（实际 {matches} 次）"
                )
            updated = updated.replace(item.old_text, item.new_text, 1)
        operations.append(
            PatchOperation(
                operation="replace",
                path=first.path,
                old_text=original,
                new_text=updated,
                expected_sha256=expected_sha256,
            )
        )
    return operations


async def edit_file(
    workspace: Workspace, context: ToolContext, value: BaseModel
) -> ToolResult:
    params = EditFileInput.model_validate(value)
    try:
        edit_workspace, paths, display_paths = bind_edit_paths(
            workspace,
            context,
            [item.path for item in params.operations],
        )
        items = [
            item.model_copy(update={"path": path})
            for item, path in zip(params.operations, paths, strict=True)
        ]
        operations = _patch_operations(edit_workspace, items)
        if any(
            item.path.casefold() == POLICY_RELATIVE_PATH.casefold()
            for item in operations
        ):
            raise ToolInputError(
                ".my-rag/permissions.json 只能通过项目设置修改"
            )
        results = await apply_workspace_patch(edit_workspace, operations)
    except WorkspacePathError as exc:
        raise ToolInputError(str(exc)) from exc
    files = [
        {
            "path": display_paths.get(item.path.casefold(), item.path),
            "operation": "overwrite" if item.operation == "write" else item.operation,
            "diff": item.diff,
            "additions": item.additions,
            "deletions": item.deletions,
            "sha256": item.sha256,
        }
        for item in results
    ]
    additions = sum(item.additions for item in results)
    deletions = sum(item.deletions for item in results)
    remaining_diff_chars = 400_000
    model_files = []
    for item in files:
        visible = dict(item)
        visible["diff"] = item["diff"][: max(0, remaining_diff_chars)]
        visible["diff_truncated"] = len(visible["diff"]) < len(item["diff"])
        remaining_diff_chars -= len(visible["diff"])
        model_files.append(visible)
    data = {"files": files, "additions": additions, "deletions": deletions}
    return ToolResult(
        data,
        f"已原子更新 {len(files)} 个文件（+{additions}/-{deletions}）",
        [
            DisplayField("变更文件", [item["path"] for item in files]),
            DisplayField("增删行", f"+{additions}/-{deletions}"),
        ],
        model_payload={**data, "files": model_files},
        context_key="workspace:edit",
        workspace_changes=tuple(item["path"] for item in files),
    )


def _fields(value: BaseModel) -> list[DisplayField]:
    params = EditFileInput.model_validate(value)
    return [DisplayField("目标文件", [item.path for item in params.operations])]


def edit_file_tool(workspace: Workspace) -> ToolSpec:
    return ToolSpec(
        "edit_file",
        "编辑文件",
        (
            "以一个原子事务创建、完整覆盖或精确替换一个或多个 UTF-8 文本文件。每个 "
            "edit_file 顶层只能包含 operations 数组；每个 operation 都必须包含 "
            "operation、path、old_text、new_text、expected_sha256 五个字段。replace 使用"
            "read_file 返回的当前 sha256，old_text 必须恰好匹配一次；同一文件可按数组顺序"
            "执行多个 replace。overwrite 使用当前 sha256、old_text 传空字符串；create 的"
            "old_text 和 expected_sha256 均传空字符串。任一步 "
            "失败则不保留本次任何变更；create 会自动创建缺失的父目录。项目外绝对路径会"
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
