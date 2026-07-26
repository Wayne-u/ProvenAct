from __future__ import annotations

from functools import partial
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.persistence.database import SessionLocal
from app.persistence.models import Conversation
from app.runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolInputError,
    ToolResult,
    ToolSpec,
)
from app.features.chat.runs.models import ConversationRun
from app.runtime.workspace.paths import Workspace, WorkspacePathError

from .install import SkillInstallError, install_skill_from_workspace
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

    source_path: str = Field(min_length=1, max_length=1000)
    scope: Literal["user", "project"] = "user"


def _run(session: Session, run_id: str) -> ConversationRun:
    run = session.get(ConversationRun, run_id)
    if not run:
        raise ToolInputError("当前运行不存在")
    return run


async def _invoke_skill(run_id: str, _context: ToolContext, value: BaseModel) -> ToolResult:
    params = InvokeSkillInput.model_validate(value)
    with SessionLocal() as session:
        run = _run(session, run_id)
        if run.active_skill_json != "{}":
            raise ToolInputError("本次运行已经激活一个 Skill")
        catalog = SkillCatalogSnapshot.model_validate_json(run.skill_catalog_json)
        skill = catalog.get(params.skill)
        if not skill or not skill.model_invocable:
            raise ToolInputError("Skill 不存在、已禁用或不允许模型调用")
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
            raise ToolInputError("必须先激活 skill-installer")
        activation = SkillActivation.model_validate_json(run.active_skill_json)
        if activation.skill.name not in {"skill-creator", "skill-installer"}:
            raise ToolInputError("install_skill 只能由 Skill 管理流程使用")
        conversation = session.get(Conversation, run.conversation_id)
        if not conversation:
            raise RuntimeError("当前运行的会话不存在")
        try:
            installed = install_skill_from_workspace(
                session,
                project_id=conversation.project_id,
                workspace=workspace,
                source_path=params.source_path,
                scope=params.scope,
            )
        except SkillInstallError as exc:
            raise ToolInputError(str(exc)) from exc
        session.commit()
    scope_label = "用户" if installed.scope == "user" else "项目"
    return ToolResult(
        {
            "skill": installed.record.name,
            "scope": installed.scope,
            "sha256": installed.record.sha256,
        },
        f"已安装{scope_label} Skill {installed.record.name}",
        [
            DisplayField("Skill", installed.record.name),
            DisplayField("范围", scope_label),
        ],
        model_payload={
            "skill": installed.record.name,
            "scope": installed.scope,
            "status": "installed",
        },
        workspace_changes=installed.changed_paths,
    )


def _bind_skill_file(run_id: str, path: str) -> tuple[Workspace, str, str]:
    if not run_id:
        raise WorkspacePathError("当前运行没有可读取的 Skill")
    relative = path.removeprefix("@skill/")
    if not relative or relative == path:
        raise WorkspacePathError("Skill 文件路径必须使用 @skill/ 前缀")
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


def skill_file_binding(run_id: str):
    return partial(_bind_skill_file, run_id)


def _fields(value: BaseModel) -> list[DisplayField]:
    params = InvokeSkillInput.model_validate(value)
    return [DisplayField("Skill", params.skill)]


def _install_fields(value: BaseModel) -> list[DisplayField]:
    params = InstallSkillInput.model_validate(value)
    return [
        DisplayField("来源目录", params.source_path),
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
                "在任何任务工具前激活一个匹配当前用户目标的 Skill。必须单独调用；"
                "一次运行只能调用一次。"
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
                "把工作区内已准备并验证的完整 Skill 目录原子安装到用户或项目范围。"
                "默认安装到用户范围；只能在 Skill 管理流程激活后调用。"
            ),
            input_model=InstallSkillInput,
            handler=install,
            format_parameters=_install_fields,
            effect="mutating",
            result_kind="file_change",
            capabilities=frozenset({"workspace_write"}),
            concurrency="run",
        ),
    ]
