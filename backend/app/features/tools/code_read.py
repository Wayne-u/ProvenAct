from __future__ import annotations

from functools import partial
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from ...runtime.tool_contracts import (
    DisplayField,
    ToolContext,
    ToolInputError,
    ToolResult,
    ToolSpec,
)
from ...runtime.workspace.authorized_paths import bind_directory_path, bind_file_path
from ...runtime.workspace.git_reader import GitReader
from ...runtime.workspace.paths import Workspace, WorkspacePathError
from ...runtime.workspace.reader import WorkspaceReader


class InspectRepositoryInput(BaseModel):
    include_git_status: bool = True


class ReadFileInput(BaseModel):
    path: str = Field(
        min_length=1,
        max_length=500,
        description="项目内相对文件路径，或经用户审批的外部绝对文件路径；不能传目录",
    )
    start_line: int = Field(default=1, ge=1, description="起始行，包含该行")
    end_line: int | None = Field(
        default=None,
        ge=1,
        description="结束行，包含该行；最多为 start_line + 399",
    )

    @model_validator(mode="after")
    def validate_range(self) -> "ReadFileInput":
        if self.end_line is not None and self.end_line < self.start_line:
            raise ValueError("end_line 不能小于 start_line")
        if self.end_line is not None and self.end_line - self.start_line > 399:
            raise ValueError("单次最多读取 400 行")
        return self


class SearchCodeInput(BaseModel):
    query: str = Field(min_length=1, max_length=300)
    path: str = Field(default=".", max_length=500)
    regex: bool = False
    glob: str = Field(default="*", min_length=1, max_length=100)
    max_results: int = Field(default=40, ge=1, le=100)


class GitDiffInput(BaseModel):
    scope: Literal["working", "staged", "all"] = "all"
    max_files: int = Field(default=30, ge=1, le=50)


async def inspect_repository(
    workspace: Workspace, _context: ToolContext, value: BaseModel
) -> ToolResult:
    params = InspectRepositoryInput.model_validate(value)
    data = WorkspaceReader(workspace).inspect()
    if params.include_git_status and data["git_repository"]:
        data["git_status"] = await GitReader(workspace).status()
    return ToolResult(
        data,
        f"识别到 {len(data['projects'])} 个项目入口",
        [
            DisplayField("工作区", data["workspace"]),
            DisplayField("项目入口", str(len(data["projects"]))),
        ],
        model_payload=data,
        context_key="workspace:inspection",
        cache_paths=(".",),
    )


async def read_file(
    workspace: Workspace, context: ToolContext, value: BaseModel
) -> ToolResult:
    params = ReadFileInput.model_validate(value)
    try:
        binding = bind_file_path(workspace, context, params.path, write=False)
        data = WorkspaceReader(binding.workspace).read(
            binding.relative, params.start_line, params.end_line
        )
    except WorkspacePathError as exc:
        raise ToolInputError(str(exc)) from exc
    if binding.external:
        data["path"] = binding.display
        data["citation"]["path"] = binding.display
    citation = data.pop("citation")
    model_payload = {**data, "sha256": data["content_hash"]}
    model_payload.pop("content_hash")
    return ToolResult(
        data,
        f"读取 {data['path']} 第 {data['start_line']}-{data['end_line']} 行",
        [
            DisplayField("文件", data["path"]),
            DisplayField("行号", f"{data['start_line']}-{data['end_line']}"),
        ],
        [citation],
        model_payload=model_payload,
        context_key=f"workspace:file:{data['path']}:{data['start_line']}:{data['end_line']}",
        cache_paths=(binding.display,),
    )


async def search_code(
    workspace: Workspace, context: ToolContext, value: BaseModel
) -> ToolResult:
    params = SearchCodeInput.model_validate(value)
    try:
        binding = bind_directory_path(workspace, context, params.path)
        data = WorkspaceReader(binding.workspace).search(
            params.query,
            binding.relative,
            regex=params.regex,
            glob=params.glob,
            max_results=params.max_results,
        )
    except (WorkspacePathError, ValueError) as exc:
        raise ToolInputError(str(exc)) from exc
    if binding.external:
        for item in [*data["matches"], *data["citations"]]:
            item["path"] = (binding.target / item["path"]).as_posix()
    citations = data.pop("citations")
    return ToolResult(
        data,
        f"找到 {len(data['matches'])} 个代码匹配",
        [DisplayField("匹配数量", str(len(data["matches"])))],
        citations,
        model_payload=data,
        context_key=f"workspace:search:{binding.display}:{params.query}",
        cache_paths=(binding.display,),
    )


async def git_diff(
    workspace: Workspace, _context: ToolContext, value: BaseModel
) -> ToolResult:
    params = GitDiffInput.model_validate(value)
    try:
        result = await GitReader(workspace).diff(params.scope, params.max_files)
    except ValueError as exc:
        raise ToolInputError(str(exc)) from exc
    data = {
        "scope": params.scope,
        "files": result.files,
        "diff": result.text,
        "truncated": result.truncated,
    }
    return ToolResult(
        data,
        f"读取 {len(result.files)} 个文件的 Git diff",
        [DisplayField("变更文件", result.files or "无")],
        result.citations,
        model_payload=data,
        context_key=f"workspace:git_diff:{params.scope}",
        cache_paths=(".",),
    )


def _fields(value: BaseModel) -> list[DisplayField]:
    fields = []
    for name, label in (("path", "路径"), ("query", "搜索词"), ("scope", "范围")):
        current = getattr(value, name, None)
        if current:
            fields.append(DisplayField(label, str(current)))
    return fields


def code_read_tools(workspace: Workspace) -> list[ToolSpec]:
    capability = frozenset({"workspace_read"})
    return [
        ToolSpec(
            "inspect_repository",
            "检查代码仓库",
            "开始代码任务时使用，识别目录、项目类型、清单文件和 Git 状态；不读取正文。",
            InspectRepositoryInput,
            partial(inspect_repository, workspace),
            _fields,
            capabilities=capability,
            cache_scope="run",
        ),
        ToolSpec(
            "search_code",
            "搜索代码",
            "按文本或正则搜索项目内或经路径审批的外部目录中的 UTF-8 代码，返回带文件和行号的代码证据。",
            SearchCodeInput,
            partial(search_code, workspace),
            _fields,
            result_kind="evidence",
            capabilities=capability,
            cache_scope="run",
        ),
        ToolSpec(
            "read_file",
            "读取代码文件",
            (
                "读取已定位文件的指定行，单次最多 400 行，返回可引用的代码证据。项目外绝对"
                "路径会暂停等待用户按路径批准。"
                "content 保留文件原始换行符；构造 edit_file.old_text 时应直接复制其中的精确子串。"
            ),
            ReadFileInput,
            partial(read_file, workspace),
            _fields,
            result_kind="evidence",
            capabilities=capability,
            cache_scope="run",
        ),
        ToolSpec(
            "git_diff",
            "查看 Git 差异",
            "查看非敏感文件的工作区或暂存区差异；不用于修改、提交或重写历史。",
            GitDiffInput,
            partial(git_diff, workspace),
            _fields,
            result_kind="evidence",
            capabilities=capability,
            cache_scope="run",
        ),
    ]
