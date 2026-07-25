from __future__ import annotations

import hashlib
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.persistence.database import SessionLocal
from app.runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolInputError,
    ToolResult,
    ToolSpec,
)
from app.features.chat.runs.models import ConversationRun

from .runtime import SkillActivation, SkillCatalogSnapshot, safe_skill_resource


class InvokeSkillInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9-]{0,63}$",
    )
    args: str = Field(default="", max_length=10_000)


class ReadSkillResourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=500)
    start_line: int = Field(default=1, ge=1)
    line_count: int = Field(default=200, ge=1, le=400)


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
    activation = SkillActivation(skill=skill, invocation="model", arguments=params.args)
    return ToolResult(
        {
            "activation": activation.model_dump(mode="json"),
            "skill": skill.name,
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


async def _read_resource(run_id: str, _context: ToolContext, value: BaseModel) -> ToolResult:
    params = ReadSkillResourceInput.model_validate(value)
    with SessionLocal() as session:
        run = _run(session, run_id)
        if run.active_skill_json == "{}":
            raise ToolInputError("当前运行尚未激活 Skill")
        activation = SkillActivation.model_validate_json(run.active_skill_json)
    try:
        path = safe_skill_resource(activation, params.path)
        payload = path.read_bytes()
        text = payload.decode("utf-8")
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ToolInputError(str(exc)) from exc
    lines = text.splitlines()
    start = params.start_line
    end = min(len(lines), start + params.line_count - 1)
    if start > max(1, len(lines)):
        raise ToolInputError("起始行超过 Skill 资源范围")
    content = "\n".join(lines[start - 1 : end])
    data = {
        "skill": activation.skill.name,
        "path": params.path,
        "start_line": start,
        "end_line": end,
        "total_lines": len(lines),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "content": content,
        "next_start_line": end + 1 if end < len(lines) else None,
    }
    return ToolResult(
        data,
        f"读取 Skill 资源 {params.path} 第 {start}-{end} 行",
        [
            DisplayField("Skill", activation.skill.name),
            DisplayField("文件", params.path),
            DisplayField("行号", f"{start}-{end}"),
        ],
        model_payload=data,
        context_key=(
            f"skill:{activation.skill.name}:{params.path}:{start}:{end}:"
            f"{data['sha256']}"
        ),
    )


def _fields(value: BaseModel) -> list[DisplayField]:
    if isinstance(value, InvokeSkillInput):
        return [DisplayField("Skill", value.skill)]
    params = ReadSkillResourceInput.model_validate(value)
    return [
        DisplayField("文件", params.path),
        DisplayField("起始行", str(params.start_line)),
    ]


def skill_tools(run_id: str) -> list[ToolSpec]:
    async def invoke(context: ToolContext, value: BaseModel) -> ToolResult:
        return await _invoke_skill(run_id, context, value)

    async def read(context: ToolContext, value: BaseModel) -> ToolResult:
        return await _read_resource(run_id, context, value)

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
            name="read_skill_resource",
            display_name="读取 Skill 资源",
            description="分页读取当前已激活 Skill 目录内的 UTF-8 文本资源。",
            input_model=ReadSkillResourceInput,
            handler=read,
            format_parameters=_fields,
            result_kind="text",
            budget_cost=0,
        ),
    ]
