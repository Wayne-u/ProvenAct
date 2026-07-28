from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel, Field

from ...runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolResult,
    ToolSpec,
)
from ...runtime.tools.errors import ToolFailure
from ...runtime.tools.execution_profile import (
    parallel_profile,
    path_read_profile,
    workspace_read_profile,
)
from ...runtime.workspace.authorized_paths import bind_file_path, bind_search_path
from ...runtime.workspace.git_reader import GitReader
from ...runtime.workspace.paths import Workspace, WorkspacePathError
from ...runtime.workspace.reader import WorkspaceReader
from ...runtime.workspace.resources import resource_key

SkillFileBinding = Callable[[str], tuple[Workspace, str, str]]


class InspectRepositoryInput(BaseModel):
    include_git_status: bool = True


class ReadFileInput(BaseModel):
    path: str = Field(
        min_length=1,
        max_length=500,
        description=(
            "项目内相对文件路径、当前 Skill 的 @skill/ 相对路径，"
            "或经用户审批的外部绝对文件路径；不能传目录"
        ),
    )
    start_line: int = Field(default=1, ge=1, description="起始行，包含该行")
    line_count: int = Field(
        default=200,
        ge=1,
        le=400,
        description="从起始行读取的最大行数",
    )


class SearchCodeInput(BaseModel):
    query: str = Field(
        min_length=1,
        max_length=300,
        description="要在文件正文中匹配的具体文本或正则；不能用于查找文件名",
    )
    path: str = Field(default=".", max_length=500)
    regex: bool = False
    glob: str = Field(default="*", min_length=1, max_length=100)
    max_results: int = Field(default=20, ge=1, le=100)


class FindFilesInput(BaseModel):
    path: str = Field(
        default=".",
        max_length=500,
        description="开始查找的项目内目录或经用户审批的外部目录",
    )
    glob: str = Field(
        min_length=1,
        max_length=100,
        description="文件名或相对路径 glob，例如 *.py 或 tests/*.py",
    )
    max_results: int = Field(default=100, ge=1, le=300)


class GitDiffInput(BaseModel):
    scope: Literal["working", "staged", "all"] = "all"
    max_files: int = Field(default=30, ge=1, le=50)


def _read_file_execution(
    workspace: Workspace,
    value: BaseModel,
    _preflight: dict,
):
    params = ReadFileInput.model_validate(value)
    if params.path.casefold().startswith("@skill/"):
        return parallel_profile()
    requested = Path(params.path).expanduser()
    target = (
        requested.resolve(strict=False)
        if requested.is_absolute()
        else (workspace.root / workspace.validate_relative(params.path)).resolve(
            strict=False
        )
    )
    return path_read_profile(workspace.root, target)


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
    workspace: Workspace,
    context: ToolContext,
    value: BaseModel,
    skill_file_binding: SkillFileBinding | None = None,
) -> ToolResult:
    params = ReadFileInput.model_validate(value)
    try:
        if params.path.startswith("@skill/"):
            if skill_file_binding is None:
                raise WorkspacePathError("当前运行没有可读取的 Skill")
            bound_workspace, relative, display = skill_file_binding(params.path)
            external = True
            target = bound_workspace.root / relative
        else:
            binding = bind_file_path(workspace, context, params.path, write=False)
            bound_workspace, relative, display = (
                binding.workspace,
                binding.relative,
                binding.display,
            )
            external = binding.external
            target = binding.target
        data = WorkspaceReader(bound_workspace).read(
            relative,
            params.start_line,
            params.start_line + params.line_count - 1,
        )
    except (ValueError, WorkspacePathError) as exc:
        raise ToolFailure(str(exc)) from exc
    if external:
        data["path"] = display
        data["citation"]["path"] = display
    citation = data.pop("citation")
    model_payload = dict(data)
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
        cache_paths=(display,),
        resource_versions={resource_key(target): data["content_hash"]},
    )


async def search_code(
    workspace: Workspace, context: ToolContext, value: BaseModel
) -> ToolResult:
    params = SearchCodeInput.model_validate(value)
    try:
        binding = bind_search_path(workspace, context, params.path)
        data = WorkspaceReader(binding.workspace).search(
            params.query,
            binding.relative,
            regex=params.regex,
            glob=params.glob,
            max_results=params.max_results,
        )
    except (WorkspacePathError, ValueError) as exc:
        raise ToolFailure(str(exc)) from exc
    if binding.external:
        for item in [*data["matches"], *data["citations"]]:
            item["path"] = (binding.workspace.root / item["path"]).as_posix()
    citations = data.pop("citations")
    return ToolResult(
        data,
        f"找到 {len(data['matches'])} 个代码匹配",
        [DisplayField("匹配数量", str(len(data["matches"])))],
        citations,
        model_payload=data,
        context_key=(
            "workspace:search:"
            f"{binding.display}:{params.query}:{params.regex}:{params.glob}:"
            f"{params.max_results}:{data['dependency_hash']}"
        ),
        cache_paths=(binding.display,),
    )


async def find_files(
    workspace: Workspace, context: ToolContext, value: BaseModel
) -> ToolResult:
    params = FindFilesInput.model_validate(value)
    try:
        binding = bind_search_path(workspace, context, params.path)
        data = WorkspaceReader(binding.workspace).find_files(
            binding.relative,
            params.glob,
            params.max_results,
        )
    except (WorkspacePathError, ValueError) as exc:
        raise ToolFailure(str(exc)) from exc
    if binding.external:
        data["paths"] = [
            (binding.workspace.root / path).as_posix() for path in data["paths"]
        ]
    return ToolResult(
        data,
        f"找到 {len(data['paths'])} 个文件",
        [DisplayField("文件数量", str(len(data["paths"])))],
        model_payload=data,
        context_key=f"workspace:files:{binding.display}:{params.glob}",
        cache_paths=(binding.display,),
    )


async def git_diff(
    workspace: Workspace, _context: ToolContext, value: BaseModel
) -> ToolResult:
    params = GitDiffInput.model_validate(value)
    try:
        result = await GitReader(workspace).diff(params.scope, params.max_files)
    except ValueError as exc:
        raise ToolFailure(str(exc)) from exc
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
    for name, label in (
        ("path", "路径"),
        ("start_line", "起始行"),
        ("line_count", "行数"),
        ("query", "搜索词"),
        ("glob", "文件模式"),
        ("scope", "范围"),
    ):
        current = getattr(value, name, None)
        if current:
            fields.append(DisplayField(label, str(current)))
    return fields


def _project_cached_read(
    _cached: BaseModel,
    invoked,
    requested: BaseModel,
):
    params = ReadFileInput.model_validate(requested)
    data = invoked.result.data
    start = int(data.get("start_line") or 0)
    end = int(data.get("end_line") or 0)
    requested_end = params.start_line + params.line_count - 1
    if (
        str(data.get("path") or "").casefold() != params.path.casefold()
        or params.start_line < start
        or requested_end > end
    ):
        return None
    lines = str(data.get("content") or "").splitlines(keepends=True)
    selected = "".join(lines[params.start_line - start : requested_end - start + 1])
    selected = selected.removesuffix("\r\n").removesuffix("\n").removesuffix("\r")
    invoked.result.data = {
        **data,
        "start_line": params.start_line,
        "end_line": requested_end,
        "content": selected,
    }
    if invoked.result.model_payload is not None:
        invoked.result.model_payload = {
            **invoked.result.model_payload,
            "start_line": params.start_line,
            "end_line": requested_end,
            "content": selected,
        }
    for citation in invoked.result.citations:
        citation.update(
            start_line=params.start_line,
            end_line=requested_end,
            locator=f"L{params.start_line}-L{requested_end}",
            excerpt=selected[:900],
        )
    invoked.result.summary = f"读取 {data['path']} 第 {params.start_line}-{requested_end} 行"
    invoked.result.fields = [
        DisplayField("文件", str(data["path"])),
        DisplayField("行号", f"{params.start_line}-{requested_end}"),
    ]
    invoked.result.context_key = (
        f"workspace:file:{data['path']}:{params.start_line}:{requested_end}"
    )
    return invoked


def _combine_cached_reads(candidates, requested: BaseModel):
    params = ReadFileInput.model_validate(requested)
    requested_end = params.start_line + params.line_count - 1
    by_hash: dict[str, list[tuple[object, dict]]] = {}
    for _cached, invoked in candidates:
        data = invoked.result.data
        if str(data.get("path") or "").casefold() != params.path.casefold():
            continue
        content_hash = str(data.get("content_hash") or "")
        if content_hash:
            by_hash.setdefault(content_hash, []).append((invoked, data))
    for items in by_hash.values():
        lines: dict[int, str] = {}
        for _invoked, data in items:
            start = int(data.get("start_line") or 0)
            for offset, line in enumerate(str(data.get("content") or "").splitlines()):
                lines[start + offset] = line
        if any(line not in lines for line in range(params.start_line, requested_end + 1)):
            continue
        invoked = items[-1][0]
        selected = "\n".join(lines[line] for line in range(params.start_line, requested_end + 1))
        data = items[-1][1]
        invoked.result.data = {
            **data,
            "start_line": params.start_line,
            "end_line": requested_end,
            "content": selected,
        }
        if invoked.result.model_payload is not None:
            invoked.result.model_payload = {
                **invoked.result.model_payload,
                "start_line": params.start_line,
                "end_line": requested_end,
                "content": selected,
            }
        citation = dict(invoked.result.citations[0]) if invoked.result.citations else {}
        citation.update(
            start_line=params.start_line,
            end_line=requested_end,
            locator=f"L{params.start_line}-L{requested_end}",
            excerpt=selected[:900],
        )
        invoked.result.citations = [citation]
        invoked.result.summary = f"读取 {data['path']} 第 {params.start_line}-{requested_end} 行"
        invoked.result.fields = [
            DisplayField("文件", str(data["path"])),
            DisplayField("行号", f"{params.start_line}-{requested_end}"),
        ]
        invoked.result.context_key = (
            f"workspace:file:{data['path']}:{params.start_line}:{requested_end}"
        )
        return invoked
    return None


def code_read_tools(
    workspace: Workspace,
    *,
    skill_file_binding: SkillFileBinding | None = None,
) -> list[ToolSpec]:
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
            execution=workspace_read_profile(workspace.root),
        ),
        ToolSpec(
            "find_files",
            "查找文件",
            (
                "按文件名或相对路径 glob 定位文件，不读取正文。路径未知时先用本工具，"
                "再把返回的具体文件传给 read_file；不要用 search_code 模拟文件列表。"
            ),
            FindFilesInput,
            partial(find_files, workspace),
            _fields,
            capabilities=capability,
            execution=workspace_read_profile(workspace.root),
        ),
        ToolSpec(
            "search_code",
            "搜索代码",
            (
                "使用必填 query 按具体文本或正则搜索项目内或经路径审批的 UTF-8 文件或目录，"
                "返回带文件和行号的代码证据。query 不是 pattern，不能用 test、TODO 等泛化"
                "占位词探测；查找文件名或列出路径使用 find_files。"
            ),
            SearchCodeInput,
            partial(search_code, workspace),
            _fields,
            result_kind="evidence",
            capabilities=capability,
            cache_scope="run",
            execution=workspace_read_profile(workspace.root),
        ),
        ToolSpec(
            "read_file",
            "读取代码文件",
            (
                "读取已定位文件的指定行，单次最多 400 行，返回可引用的代码证据。项目外绝对"
                "路径会暂停等待用户按路径批准；活动 Skill 的资源使用 @skill/ 相对路径读取。"
                "path 必须是具体文件，不能传目录；路径未知时先用 find_files。"
                "edit_file 会统一 CRLF/LF 后进行严格唯一匹配，仍应只提供足以唯一定位的最小原文。"
            ),
            ReadFileInput,
            partial(read_file, workspace, skill_file_binding=skill_file_binding),
            _fields,
            result_kind="evidence",
            capabilities=capability,
            cache_scope="run",
            cache_resolver=_project_cached_read,
            cache_aggregator=_combine_cached_reads,
            execution_resolver=partial(_read_file_execution, workspace),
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
            execution=workspace_read_profile(workspace.root),
        ),
    ]
