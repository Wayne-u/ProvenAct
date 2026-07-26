from __future__ import annotations

import os
import shutil
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.persistence.models import utcnow
from app.runtime.workspace.paths import (
    Workspace,
    WorkspacePathError,
    is_link_or_junction,
)
from app.features.projects.models import Project, ProjectDisabledSkill
from app.features.projects.service import require_project

from .bundled import skill_is_removable
from .loader import load_effective_skills
from .models import SkillRecord


class SkillError(ValueError):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def _project_root(project: Project):
    try:
        return Workspace.open(project.root_path).root
    except WorkspacePathError as exc:
        raise SkillError(409, "project_root_unavailable", str(exc)) from exc


def project_skills(session: Session, project_id: str) -> dict[str, SkillRecord]:
    project = require_project(session, project_id)
    records = load_effective_skills(
        _project_root(project),
        get_settings().user_skills_dir,
    )
    disabled = set(
        session.scalars(
            select(ProjectDisabledSkill.skill_name).where(
                ProjectDisabledSkill.project_id == project_id
            )
        )
    )
    return {
        name: record.with_enabled(name not in disabled)
        for name, record in records.items()
    }


def require_skill(session: Session, project_id: str, name: str) -> SkillRecord:
    record = project_skills(session, project_id).get(name)
    if not record:
        raise SkillError(404, "skill_not_found", "Skill 不存在")
    return record


def set_skill_enabled(
    session: Session,
    project_id: str,
    name: str,
    *,
    enabled: bool,
    expected_sha256: str,
) -> SkillRecord:
    project = require_project(session, project_id)
    if project.archived_at is not None:
        raise SkillError(409, "project_archived", "项目已归档，请先恢复")
    record = require_skill(session, project_id, name)
    if not record.valid:
        raise SkillError(422, "skill_invalid", "无效 Skill 不能切换状态")
    if record.sha256 != expected_sha256:
        raise SkillError(409, "skill_changed", "Skill 已被修改，请刷新")
    if enabled:
        session.execute(
            delete(ProjectDisabledSkill).where(
                ProjectDisabledSkill.project_id == project_id,
                ProjectDisabledSkill.skill_name == name,
            )
        )
    else:
        existing = session.get(ProjectDisabledSkill, (project_id, name))
        if not existing:
            session.add(
                ProjectDisabledSkill(
                    project_id=project_id,
                    skill_name=name,
                    disabled_at=utcnow(),
                )
            )
    session.flush()
    return record.with_enabled(enabled)


def uninstall_skill(
    session: Session,
    project_id: str,
    name: str,
    *,
    expected_sha256: str,
) -> None:
    project = require_project(session, project_id)
    if project.archived_at is not None:
        raise SkillError(409, "project_archived", "项目已归档，请先恢复")
    record = require_skill(session, project_id, name)
    if not skill_is_removable(record):
        raise SkillError(409, "skill_managed", "应用管理 Skill 不能卸载")
    if record.sha256 != expected_sha256:
        raise SkillError(409, "skill_changed", "Skill 已被修改，请刷新")

    collection = (
        get_settings().user_skills_dir
        if record.source == "user"
        else _project_root(project) / ".claude" / "skills"
    )
    target = collection / record.name
    absolute_target = Path(os.path.abspath(target))
    absolute_record = Path(os.path.abspath(record.root))
    absolute_collection = Path(os.path.abspath(collection))
    if (
        absolute_target != absolute_record
        or absolute_target.parent != absolute_collection
        or not os.path.lexists(absolute_target)
    ):
        raise SkillError(409, "skill_changed", "Skill 路径已变化，请刷新")

    if is_link_or_junction(absolute_target):
        if absolute_target.is_symlink():
            absolute_target.unlink()
        else:
            os.rmdir(absolute_target)
    else:
        shutil.rmtree(absolute_target)

    disabled = delete(ProjectDisabledSkill).where(
        ProjectDisabledSkill.skill_name == name
    )
    if record.source == "project":
        disabled = disabled.where(ProjectDisabledSkill.project_id == project_id)
    session.execute(disabled)
    session.flush()
