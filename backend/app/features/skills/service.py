from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.persistence.models import utcnow
from app.runtime.workspace.paths import Workspace, WorkspacePathError
from app.features.projects.models import Project, ProjectDisabledSkill
from app.features.projects.service import require_project

from .loader import BUILTIN_SKILLS_ROOT, load_effective_skills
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
        BUILTIN_SKILLS_ROOT,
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
