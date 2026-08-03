from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.persistence.database import SessionLocal
from app.runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolResult,
    ToolSpec,
)
from app.runtime.tools.errors import ToolFailure
from app.features.chat.runs.models import ConversationRun, RunEvent
from app.runtime.workspace.paths import Workspace

from .runtime import MAX_SKILL_LOADS_PER_RUN, SkillCatalogSnapshot


class InvokeSkillInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9-]{0,63}$",
    )
    args: str = Field(default="", max_length=10_000)


def _run(session: Session, run_id: str) -> ConversationRun:
    run = session.get(ConversationRun, run_id)
    if not run:
        raise ToolFailure("当前运行不存在", retryable=False)
    return run


async def _invoke_skill(run_id: str, _context: ToolContext, value: BaseModel) -> ToolResult:
    params = InvokeSkillInput.model_validate(value)
    with SessionLocal() as session:
        run = _run(session, run_id)
        load_count = session.scalar(
            select(func.count())
            .select_from(RunEvent)
            .where(
                RunEvent.run_id == run_id,
                RunEvent.event_type == "skill_activated",
            )
        ) or 0
        if load_count >= MAX_SKILL_LOADS_PER_RUN:
            raise ToolFailure(
                f"本次运行已加载 {MAX_SKILL_LOADS_PER_RUN} 次 Skill，没有继续加载进展空间",
                code="NO_PROGRESS",
                retryable=False,
            )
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
        f"已加载 Skill {skill.name}",
        [
            DisplayField("Skill", skill.name),
            DisplayField("来源", skill.source),
        ],
        model_payload={
            "skill": skill.name,
            "version": skill.version,
            "sha256": skill.sha256,
            "source": skill.source,
            "status": "loaded",
        },
    )


def _fields(value: BaseModel) -> list[DisplayField]:
    params = InvokeSkillInput.model_validate(value)
    return [DisplayField("Skill", params.skill)]


def skill_tools(run_id: str, _workspace: Workspace) -> list[ToolSpec]:
    async def invoke(context: ToolContext, value: BaseModel) -> ToolResult:
        return await _invoke_skill(run_id, context, value)

    return [
        ToolSpec(
            name="invoke_skill",
            display_name="Skill",
            description=(
                "加载一个匹配当前用户目标或已确认文件路径的 Skill。应尽早且单独调用；"
                "必要的只读检查后仍可调用，一个运行最多成功加载四次。"
            ),
            input_model=InvokeSkillInput,
            handler=invoke,
            format_parameters=_fields,
            result_kind="control",
            budget_cost=0,
            exclusive_round=True,
        ),
    ]
