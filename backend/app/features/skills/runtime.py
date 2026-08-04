from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.ingestion.chunking import token_count
from .models import SkillRecord
from .storage import store_skill_content


MAX_CATALOG_TOKENS = 2_000
CATALOG_MIN_TOKENS = 256
MAX_SKILL_LOADS_PER_RUN = 4
SKILL_CATALOG_PREFIX = "以下是本次运行已启用 Skill 的权威目录"


class SkillSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str
    version: str = ""
    argument_hint: str = ""
    when_to_use: str = ""
    allowed_tools: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    user_invocable: bool = True
    model_invocable: bool = True
    source: Literal["project", "user", "system"]
    root: str
    relative_path: str
    sha256: str
    content_tokens: int

    @classmethod
    def from_record(cls, record: SkillRecord, *, content_tokens: int) -> "SkillSnapshot":
        if not record.valid or not record.enabled or record.content is None:
            raise ValueError("只能快照有效且已启用的 Skill")
        return cls(
            name=record.name,
            description=record.description,
            version=record.version,
            argument_hint=record.argument_hint,
            when_to_use=record.when_to_use,
            allowed_tools=record.allowed_tools,
            paths=record.paths,
            user_invocable=record.user_invocable,
            model_invocable=record.model_invocable,
            source=record.source,
            root=str(record.root),
            relative_path=record.relative_path,
            sha256=record.sha256,
            content_tokens=content_tokens,
        )


class SkillCatalogSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[2] = 2
    skills: tuple[SkillSnapshot, ...] = ()

    def get(self, name: str) -> SkillSnapshot | None:
        return next((skill for skill in self.skills if skill.name == name), None)


class SkillActivation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[2] = 2
    skill: SkillSnapshot
    invocation: Literal["manual", "model"]
    arguments: str = Field(default="", max_length=10_000)


@dataclass(frozen=True)
class ProjectSkillMaterial:
    catalog: SkillCatalogSnapshot
    records: tuple[SkillRecord, ...]

    def content_for(self, sha256: str) -> str:
        for record in self.records:
            if record.sha256 == sha256 and record.content is not None:
                return record.content
        raise RuntimeError("Skill 正文材料不存在")


def read_project_skill_material(session: Session, project_id: str) -> ProjectSkillMaterial:
    from .service import project_skills

    records = tuple(
        record
        for record in project_skills(session, project_id).values()
        if record.enabled and record.valid
    )
    snapshots = []
    for record in records:
        if record.content is None:
            raise ValueError(f"Skill {record.name} 没有可快照的正文")
        snapshots.append(
            SkillSnapshot.from_record(
                record,
                content_tokens=token_count(record.content),
            )
        )
    return ProjectSkillMaterial(
        catalog=SkillCatalogSnapshot(
            skills=tuple(sorted(snapshots, key=lambda item: item.name))
        ),
        records=records,
    )


def snapshot_project_skills(session: Session, project_id: str) -> SkillCatalogSnapshot:
    material = read_project_skill_material(session, project_id)
    expected_tokens = {skill.sha256: skill.content_tokens for skill in material.catalog.skills}
    for record in material.records:
        if store_skill_content(session, record) != expected_tokens[record.sha256]:
            raise RuntimeError("Skill 正文快照 Token 统计不一致")
    session.flush()
    return material.catalog


def catalog_system_message(
    catalog: SkillCatalogSnapshot,
    *,
    context_window: int,
) -> dict[str, str] | None:
    if not catalog.skills:
        return None
    budget = min(MAX_CATALOG_TOKENS, max(CATALOG_MIN_TOKENS, context_window // 100))
    heading = (
        f"{SKILL_CATALOG_PREFIX}；Skill 可以来自用户或项目来源，"
        "不等同于工作区文件。用户询问有哪些 Skill、Skill 能力或使用方式时，直接依据"
        "此目录回答，不得搜索工作区。用户目标与某项“可自动调用”Skill 的说明明确匹配时，"
        "应尽早单独调用 invoke_skill；若必须先读取或搜索以确认文件类型，可在得到证据后"
        "加载，但必须早于编辑、Shell 等修改或执行型工具。paths 是 Skill 自己声明的"
        "适用工作区路径模式；"
        "没有明确匹配项时直接处理任务。一个运行可以按需依次加载多个 Skill；"
        "Skill 不提供、移除或预批准工具。\n"
    )
    automatic = tuple(skill for skill in catalog.skills if skill.model_invocable)

    def render(
        skills: tuple[SkillSnapshot, ...],
        *,
        description_limit: int | None,
        include_use: bool,
        include_paths: bool,
        include_modes: bool,
    ) -> str:
        lines = []
        for skill in skills:
            description = skill.description
            if description_limit and len(description) > description_limit:
                description = description[: description_limit - 1].rstrip() + "…"
            use = f"；适用：{skill.when_to_use}" if include_use and skill.when_to_use else ""
            paths = (
                f"；路径：{', '.join(skill.paths[:6])}" + ("…" if len(skill.paths) > 6 else "")
                if include_paths and skill.paths
                else ""
            )
            modes = []
            if include_modes and skill.user_invocable:
                modes.append("可手动调用")
            if include_modes and skill.model_invocable:
                modes.append("可自动调用")
            label = f"（{'、'.join(modes)}）" if modes else ""
            details = (
                f"{description}{use}{paths}"
                if description_limit is not None
                else paths.removeprefix("；")
            )
            detail = f": {details}" if details else ""
            lines.append(f"- {skill.name}{label}{detail}")
        return heading + "\n".join(lines)

    candidates = (
        render(
            catalog.skills,
            description_limit=None if not catalog.skills else 250,
            include_use=True,
            include_paths=True,
            include_modes=True,
        ),
        render(
            automatic,
            description_limit=250,
            include_use=True,
            include_paths=True,
            include_modes=True,
        ),
        render(
            automatic,
            description_limit=160,
            include_use=False,
            include_paths=True,
            include_modes=False,
        ),
        render(
            automatic,
            description_limit=80,
            include_use=False,
            include_paths=True,
            include_modes=False,
        ),
        render(
            automatic,
            description_limit=None,
            include_use=False,
            include_paths=True,
            include_modes=False,
        ),
    )
    for content in candidates:
        if token_count(content) <= budget:
            return {"role": "system", "content": content}

    priority = {"project": 0, "user": 1, "system": 2}
    ordered = tuple(sorted(automatic, key=lambda item: (priority[item.source], item.name)))
    included: list[SkillSnapshot] = []
    for skill in ordered:
        candidate = render(
            tuple([*included, skill]),
            description_limit=None,
            include_use=False,
            include_paths=True,
            include_modes=False,
        )
        omitted = len(ordered) - len(included) - 1
        suffix = f"\n- …另有 {omitted} 项未披露" if omitted else ""
        if token_count(candidate + suffix) > budget:
            break
        included.append(skill)
    omitted = len(ordered) - len(included)
    content = render(
        tuple(included),
        description_limit=None,
        include_use=False,
        include_paths=True,
        include_modes=False,
    )
    if omitted:
        content += f"\n- …另有 {omitted} 项未披露"
    if not included or token_count(content) > budget:
        raise ValueError("Skill 目录基础说明超过上下文预算")
    return {"role": "system", "content": content}


def _activation_content(
    activation: SkillActivation,
    content: str,
) -> str:
    skill = activation.skill
    skill_root = str(skill.root)
    python_executable = str(Path(sys.executable).resolve())
    expanded_content = content.replace("${CLAUDE_SKILL_DIR}", skill_root).replace(
        "${PROVENACT_PYTHON}", python_executable
    )
    return (
        f"当前运行已加载 Skill `{skill.name}`（来源 {skill.source}，SHA {skill.sha256}）。"
        f"\nSkill 根目录（实际文件系统路径）：`{skill_root}`。"
        "SKILL.md 正文已完整注入；不要再次读取它。"
        "仅在正文明确引用附属资源时，按需读取具体文件，不要枚举 Skill 根目录。"
        "\n\n"
        f"{expanded_content}"
        "\n\n"
        "当前 Shell 是 PowerShell 7。不能照抄 Bash 管道、head、/tmp 等示例，"
        "必须改写为 PowerShell 等价命令。"
    )


def activation_system_message(
    activation: SkillActivation,
    content: str,
) -> dict[str, str]:
    return {"role": "system", "content": _activation_content(activation, content)}


def activation_context_message(
    activation: SkillActivation,
    content: str,
) -> dict[str, str]:
    return {"role": "user", "content": _activation_content(activation, content)}


def catalog_hash(catalog: SkillCatalogSnapshot) -> str:
    payload = json.dumps(
        [
            {
                "name": item.name,
                "sha256": item.sha256,
                "source": item.source,
                "enabled": True,
            }
            for item in catalog.skills
        ],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
