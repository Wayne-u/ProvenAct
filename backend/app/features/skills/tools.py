from __future__ import annotations

import sys
from functools import partial
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.persistence.database import SessionLocal
from app.persistence.models import Conversation
from app.runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolResult,
    ToolSpec,
)
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.execution_profile import serial_profile
from app.runtime.execution.command_executor import CommandExecutor, CommandRequest
from app.runtime.execution.shell_output import ShellOutputCapture
from app.runtime.tools.artifacts import tool_working_directory
from app.features.network.downloader import WebAccessError
from app.features.network.runtime import parse_run_network_snapshot
from app.features.chat.runs.models import ConversationRun
from app.runtime.workspace.paths import Workspace, WorkspacePathError

from .github_source import (
    GitHubSkillSourceError,
    github_skill_directories,
    parse_github_skill_url,
)
from .install import (
    InstalledSkill,
    SkillInstallError,
    install_skill_from_directory,
    install_skill_from_workspace,
)
from .runtime import SkillActivation, SkillCatalogSnapshot, safe_skill_resource


class InvokeSkillInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9-]{0,63}$",
    )
    args: str = Field(default="", max_length=10_000)


class InstallSkillInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(
        min_length=1,
        max_length=2000,
        description="工作区内相对目录，或 GitHub 仓库/tree 目录 URL",
    )
    scope: Literal["user", "project"] = "user"


class RunSkillScriptInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        min_length=1,
        max_length=1_000,
        description="当前 Skill 中以 @skill/scripts/ 开头的 Python 脚本路径",
    )
    arguments: list[Annotated[str, Field(max_length=2_000)]] = Field(
        default_factory=list,
        max_length=32,
    )
    timeout_seconds: int = Field(default=30, ge=1, le=120)


def _run(session: Session, run_id: str) -> ConversationRun:
    run = session.get(ConversationRun, run_id)
    if not run:
        raise ToolFailure("当前运行不存在", retryable=False)
    return run


async def _invoke_skill(run_id: str, _context: ToolContext, value: BaseModel) -> ToolResult:
    params = InvokeSkillInput.model_validate(value)
    with SessionLocal() as session:
        run = _run(session, run_id)
        if run.active_skill_json != "{}":
            raise ToolFailure("本次运行已经激活一个 Skill", retryable=False)
        catalog = SkillCatalogSnapshot.model_validate_json(run.skill_catalog_json)
        skill = catalog.get(params.skill)
        if not skill or not skill.model_invocable:
            raise ToolFailure(
                "Skill 不存在、已禁用或不允许模型调用",
                retryable=False,
            )
    return ToolResult(
        {
            "skill": skill.name,
            "args": params.args,
            "sha256": skill.sha256,
            "source": skill.source,
        },
        f"已激活 Skill {skill.name}",
        [
            DisplayField("Skill", skill.name),
            DisplayField("来源", skill.source),
        ],
        model_payload={
            "skill": skill.name,
            "version": skill.version,
            "sha256": skill.sha256,
            "source": skill.source,
            "status": "activated",
        },
    )


async def _install_skill(
    run_id: str,
    workspace: Workspace,
    _context: ToolContext,
    value: BaseModel,
) -> ToolResult:
    params = InstallSkillInput.model_validate(value)
    with SessionLocal() as session:
        run = _run(session, run_id)
        if run.active_skill_json == "{}":
            raise ToolFailure("必须先激活 skill-installer", retryable=False)
        activation = SkillActivation.model_validate_json(run.active_skill_json)
        if activation.skill.name not in {"skill-creator", "skill-installer"}:
            raise ToolFailure("install_skill 只能由 Skill 管理流程使用", retryable=False)
        conversation = session.get(Conversation, run.conversation_id)
        if not conversation:
            raise RuntimeError("当前运行的会话不存在")
        project_id = conversation.project_id
        network = parse_run_network_snapshot(run.network_snapshot_json)

    installed: list[InstalledSkill] = []
    rejected: list[dict[str, str]] = []

    def install_sources(sources) -> None:
        with SessionLocal() as session:
            for source in sources:
                try:
                    installed.append(
                        install_skill_from_directory(
                            session,
                            project_id=project_id,
                            workspace=workspace,
                            source=source,
                            scope=params.scope,
                        )
                    )
                except SkillInstallError as exc:
                    rejected.append({"skill": source.name, "reason": str(exc)})
            session.commit()

    try:
        github_source = parse_github_skill_url(params.source)
    except GitHubSkillSourceError:
        github_source = None
    if github_source:
        if not network.fetch_available:
            raise ToolFailure(
                "当前运行未启用网页抓取，不能从 GitHub 安装 Skill",
                retryable=False,
            )
        try:
            async with github_skill_directories(
                params.source,
                blocked_domains=network.blocked_domains,
            ) as sources:
                install_sources(sources)
        except (GitHubSkillSourceError, WebAccessError) as exc:
            raise ToolFailure(str(exc)) from exc
    elif "://" in params.source:
        raise ToolFailure("安装来源只支持 GitHub HTTPS URL 或工作区相对目录")
    else:
        with SessionLocal() as session:
            try:
                installed.append(
                    install_skill_from_workspace(
                        session,
                        project_id=project_id,
                        workspace=workspace,
                        source_path=params.source,
                        scope=params.scope,
                    )
                )
            except SkillInstallError as exc:
                raise ToolFailure(str(exc)) from exc
            session.commit()
    if not installed:
        detail = "；".join(
            f"{item['skill']}：{item['reason']}" for item in rejected[:8]
        )
        raise ToolFailure(detail or "没有可安装的 Skill")

    scope_label = "用户" if params.scope == "user" else "项目"
    installed_names = [item.record.name for item in installed]
    changed_paths = tuple(
        path
        for item in installed
        for path in item.changed_paths
    )
    return ToolResult(
        {
            "installed": [
                {"skill": item.record.name, "sha256": item.record.sha256}
                for item in installed
            ],
            "rejected": rejected,
            "scope": params.scope,
        },
        (
            f"已安装 {len(installed)} 个{scope_label} Skill"
            + (f"，{len(rejected)} 个未安装" if rejected else "")
        ),
        [
            DisplayField("已安装", installed_names),
            *(
                [DisplayField(
                    "未安装",
                    [f"{item['skill']}：{item['reason']}" for item in rejected[:20]],
                )]
                if rejected
                else []
            ),
            DisplayField("范围", scope_label),
        ],
        model_payload={
            "installed": installed_names,
            "rejected": rejected[:20],
            "scope": params.scope,
            "status": "installed",
        },
        workspace_changes=changed_paths,
    )


def _bind_skill_file(run_id: str, path: str) -> tuple[Workspace, str, str]:
    if not run_id:
        raise WorkspacePathError("当前运行没有可读取的 Skill")
    relative = path.removeprefix("@skill/")
    if relative == path:
        raise WorkspacePathError("Skill 文件路径必须使用 @skill/ 前缀")
    if not relative:
        raise WorkspacePathError(
            "read_file 需要具体的 Skill 文件，例如 @skill/REFERENCE.md；不能读取 @skill/ 目录"
        )
    with SessionLocal() as session:
        run = _run(session, run_id)
        if run.active_skill_json == "{}":
            raise WorkspacePathError("当前运行尚未激活 Skill")
        activation = SkillActivation.model_validate_json(run.active_skill_json)
    try:
        resolved = safe_skill_resource(activation, relative)
        workspace = Workspace.open(activation.skill.root)
    except (OSError, ValueError, WorkspacePathError) as exc:
        raise WorkspacePathError(str(exc)) from exc
    return workspace, workspace.relative(resolved), f"@skill/{relative}"


def _active_skill(run_id: str) -> SkillActivation:
    with SessionLocal() as session:
        run = _run(session, run_id)
        if run.active_skill_json == "{}":
            raise ToolFailure("当前运行尚未激活 Skill", retryable=False)
        return SkillActivation.model_validate_json(run.active_skill_json)


def _script_argument(
    activation: SkillActivation,
    workspace: Workspace,
    value: str,
) -> str:
    if "\x00" in value:
        raise ToolFailure("脚本参数包含空字符")
    if value.startswith("@skill/"):
        try:
            return str(safe_skill_resource(activation, value.removeprefix("@skill/")))
        except (OSError, ValueError) as exc:
            raise ToolFailure(str(exc)) from exc
    if value.startswith("@workspace/"):
        try:
            return str(workspace.resolve(value.removeprefix("@workspace/")))
        except WorkspacePathError as exc:
            raise ToolFailure(str(exc)) from exc
    path = Path(value)
    if path.is_absolute():
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise ToolFailure(f"脚本输入路径不存在：{value}") from exc
        if not resolved.is_file() and not resolved.is_dir():
            raise ToolFailure(f"脚本输入路径不存在：{value}")
        return str(resolved)
    if "/" in value or "\\" in value:
        raise ToolFailure("相对路径参数必须使用 @workspace/ 或 @skill/ 前缀")
    return value


async def _run_skill_script(
    run_id: str,
    workspace: Workspace,
    context: ToolContext,
    value: BaseModel,
) -> ToolResult:
    params = RunSkillScriptInput.model_validate(value)
    if not context.call_id:
        raise RuntimeError("Skill 脚本调用缺少 call_id")
    activation = _active_skill(run_id)
    if not params.path.startswith("@skill/scripts/"):
        raise ToolFailure("Skill 脚本路径必须以 @skill/scripts/ 开头")
    try:
        script = safe_skill_resource(
            activation,
            params.path.removeprefix("@skill/"),
        )
    except (OSError, ValueError) as exc:
        raise ToolFailure(str(exc)) from exc
    if script.suffix.casefold() != ".py":
        raise ToolFailure("run_skill_script 只执行当前 Skill 的 Python 脚本")
    arguments = tuple(
        _script_argument(activation, workspace, item)
        for item in params.arguments
    )
    working_directory = tool_working_directory(run_id, context.call_id)
    async with ShellOutputCapture(
        run_id,
        context.call_id,
        progress_sink=context.report_progress,
    ) as capture:
        result = await CommandExecutor().run(
            CommandRequest(
                (sys.executable, str(script), *arguments),
                working_directory,
                timeout_seconds=params.timeout_seconds,
                max_output_bytes=2 * 1024 * 1024,
                output_sink=capture.write,
            )
        )
        artifact_path = capture.artifact_path
    generated = [
        path.relative_to(working_directory).as_posix()
        for path in sorted(working_directory.rglob("*"))
        if path.is_file()
    ]
    summary = (
        f"Skill 脚本退出码 {result.exit_code}"
        if not result.timed_out
        else "Skill 脚本执行超时"
    )
    return ToolResult(
        {
            "path": params.path,
            "arguments": params.arguments,
            "exit_code": result.exit_code,
            "stdout_tail": result.stdout,
            "stderr_tail": result.stderr,
            "elapsed_ms": result.elapsed_ms,
            "timed_out": result.timed_out,
            "truncated": result.truncated,
            "working_directory": str(working_directory),
            "generated_files": generated[:100],
        },
        summary,
        [
            DisplayField("脚本", params.path),
            DisplayField("退出码", str(result.exit_code)),
            *(
                [DisplayField("生成文件", generated[:20])]
                if generated
                else []
            ),
        ],
        model_payload={
            "path": params.path,
            "exit_code": result.exit_code,
            "stdout_tail": result.stdout,
            "stderr_tail": result.stderr,
            "timed_out": result.timed_out,
            "truncated": result.truncated,
            "working_directory": str(working_directory),
            "generated_files": generated[:100],
        },
        artifact_path=artifact_path,
        artifact_media_type="text/plain",
        is_error=result.exit_code != 0 or result.timed_out,
    )


def skill_file_binding(run_id: str):
    return partial(_bind_skill_file, run_id)


def _fields(value: BaseModel) -> list[DisplayField]:
    params = InvokeSkillInput.model_validate(value)
    return [DisplayField("Skill", params.skill)]


def _install_fields(value: BaseModel) -> list[DisplayField]:
    params = InstallSkillInput.model_validate(value)
    return [
        DisplayField("来源", params.source),
        DisplayField("范围", "用户" if params.scope == "user" else "项目"),
    ]


def _script_fields(value: BaseModel) -> list[DisplayField]:
    params = RunSkillScriptInput.model_validate(value)
    return [DisplayField("脚本", params.path)]


def skill_tools(run_id: str, workspace: Workspace) -> list[ToolSpec]:
    async def invoke(context: ToolContext, value: BaseModel) -> ToolResult:
        return await _invoke_skill(run_id, context, value)

    async def install(context: ToolContext, value: BaseModel) -> ToolResult:
        return await _install_skill(run_id, workspace, context, value)

    async def run_script(context: ToolContext, value: BaseModel) -> ToolResult:
        return await _run_skill_script(run_id, workspace, context, value)

    return [
        ToolSpec(
            name="invoke_skill",
            display_name="Skill",
            description=(
                "激活一个匹配当前用户目标或已确认文件路径的 Skill。应尽早且单独调用；"
                "必要的只读检查后仍可调用，一次运行只能尝试一次。"
            ),
            input_model=InvokeSkillInput,
            handler=invoke,
            format_parameters=_fields,
            result_kind="control",
            budget_cost=0,
            exclusive_round=True,
        ),
        ToolSpec(
            name="install_skill",
            display_name="安装 Skill",
            description=(
                "从 GitHub 仓库/tree 目录或工作区相对目录发现、校验并安装 Skill。"
                "GitHub 仓库中的多个 Skill 一次完成；默认安装到用户范围。"
            ),
            input_model=InstallSkillInput,
            handler=install,
            format_parameters=_install_fields,
            execution=serial_profile(effect="mutating"),
            result_kind="file_change",
            capabilities=frozenset({"workspace_write"}),
        ),
        ToolSpec(
            name="run_skill_script",
            display_name="运行 Skill 脚本",
            description=(
                "在隔离的运行 Artifact 目录中执行当前 Skill 自带的 Python 脚本。"
                "脚本必须使用 @skill/scripts/ 路径；工作区输入使用 @workspace/ 前缀。"
                "不得先把脚本复制到项目，也不得用此工具安装依赖。"
            ),
            input_model=RunSkillScriptInput,
            handler=run_script,
            format_parameters=_script_fields,
            result_kind="execution",
            capabilities=frozenset({"process_execute"}),
            execution=serial_profile(effect="mutating"),
        ),
    ]
