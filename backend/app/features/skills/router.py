from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.persistence.database import get_session
from app.features.projects.service import ProjectError
from app.runtime.file_manager import reveal_in_file_manager

from .schemas import SkillDetailRead, SkillStateUpdate, SkillSummaryRead
from .service import (
    SkillError,
    project_skills,
    require_skill,
    set_skill_enabled,
    uninstall_skill,
)


router = APIRouter(prefix="/projects/{project_id}/skills", tags=["skills"])


def _raise_http(exc: SkillError | ProjectError) -> None:
    raise HTTPException(
        exc.status_code,
        {"code": exc.code, "message": str(exc)},
    ) from exc


@router.get("", response_model=list[SkillSummaryRead])
def get_skills(
    project_id: str,
    session: Session = Depends(get_session),
) -> list[SkillSummaryRead]:
    try:
        records = project_skills(session, project_id)
    except (SkillError, ProjectError) as exc:
        _raise_http(exc)
    return [
        SkillSummaryRead.from_record(record)
        for record in sorted(records.values(), key=lambda item: item.name)
    ]


@router.get("/{skill_name}", response_model=SkillDetailRead)
def get_skill(
    project_id: str,
    skill_name: str,
    session: Session = Depends(get_session),
) -> SkillDetailRead:
    try:
        return SkillDetailRead.from_record(require_skill(session, project_id, skill_name))
    except (SkillError, ProjectError) as exc:
        _raise_http(exc)


@router.put("/{skill_name}", response_model=SkillSummaryRead)
def put_skill_state(
    project_id: str,
    skill_name: str,
    body: SkillStateUpdate,
    session: Session = Depends(get_session),
) -> SkillSummaryRead:
    try:
        record = set_skill_enabled(
            session,
            project_id,
            skill_name,
            enabled=body.enabled,
            expected_sha256=body.expected_sha256,
        )
    except (SkillError, ProjectError) as exc:
        _raise_http(exc)
    session.commit()
    return SkillSummaryRead.from_record(record)


@router.post("/{skill_name}/reveal", status_code=204)
def reveal_skill(
    project_id: str,
    skill_name: str,
    session: Session = Depends(get_session),
) -> Response:
    try:
        record = require_skill(session, project_id, skill_name)
        reveal_in_file_manager(record.root)
    except (SkillError, ProjectError) as exc:
        _raise_http(exc)
    except OSError as exc:
        raise HTTPException(409, f"无法打开 Skill 目录：{exc}") from exc
    return Response(status_code=204)


@router.delete("/{skill_name}", status_code=204)
def delete_skill(
    project_id: str,
    skill_name: str,
    expected_sha256: str = Query(max_length=64),
    session: Session = Depends(get_session),
) -> Response:
    try:
        uninstall_skill(
            session,
            project_id,
            skill_name,
            expected_sha256=expected_sha256,
        )
    except (SkillError, ProjectError) as exc:
        _raise_http(exc)
    session.commit()
    return Response(status_code=204)
