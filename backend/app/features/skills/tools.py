from __future__ import annotations

from typing import Literal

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
from app.features.network.downloader import WebAccessError
from app.features.network.runtime import parse_run_network_snapshot
from app.features.chat.runs.models import ConversationRun
from app.runtime.workspace.paths import Workspace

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
from .runtime import SkillActivation, SkillCatalogSnapshot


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
        detail = "；".join(f"{item['skill']}：{item['reason']}" for item in rejected[:8])
        raise ToolFailure(detail or "没有可安装的 Skill")

    scope_label = "用户" if params.scope == "user" else "项目"
    installed_names = [item.record.name for item in installed]
    changed_paths = tuple(path for item in installed for path in item.changed_paths)
    return ToolResult(
        {
            "installed": [
                {"skill": item.record.name, "sha256": item.record.sha256} for item in installed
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
                [
                    DisplayField(
                        "未安装",
                        [f"{item['skill']}：{item['reason']}" for item in rejected[:20]],
                    )
                ]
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


def _fields(value: BaseModel) -> list[DisplayField]:
    params = InvokeSkillInput.model_validate(value)
    return [DisplayField("Skill", params.skill)]


def _install_fields(value: BaseModel) -> list[DisplayField]:
    params = InstallSkillInput.model_validate(value)
    return [
        DisplayField("来源", params.source),
        DisplayField("范围", "用户" if params.scope == "user" else "项目"),
    ]


def skill_tools(run_id: str, workspace: Workspace) -> list[ToolSpec]:
    async def invoke(context: ToolContext, value: BaseModel) -> ToolResult:
        return await _invoke_skill(run_id, context, value)

    async def install(context: ToolContext, value: BaseModel) -> ToolResult:
        return await _install_skill(run_id, workspace, context, value)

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
    ]
