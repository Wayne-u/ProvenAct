from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from ...persistence.database import get_session
from .models import Project
from .schemas import (
    MountedKnowledgeBaseRead,
    ProjectCreate,
    ProjectDirectoryListing,
    ProjectKnowledgeBasesUpdate,
    ProjectRead,
    ProjectUpdate,
)
from .service import (
    ProjectError,
    archive_project,
    browse_project_directories,
    create_project,
    list_projects,
    mounted_knowledge_bases,
    permanently_delete_project,
    rename_project,
    replace_knowledge_bases,
    restore_project,
)


router = APIRouter(prefix="/projects", tags=["projects"])


def _raise_http(exc: ProjectError) -> None:
    raise HTTPException(
        exc.status_code,
        {"code": exc.code, "message": str(exc)},
    ) from exc


def _project_reads(session: Session, projects: list[Project]) -> list[ProjectRead]:
    mounted = mounted_knowledge_bases(session, [project.id for project in projects])
    return [
        ProjectRead(
            id=project.id,
            name=project.name,
            root_path=project.root_path,
            archived_at=project.archived_at,
            created_at=project.created_at,
            updated_at=project.updated_at,
            knowledge_bases=[
                MountedKnowledgeBaseRead(id=knowledge_base.id, name=knowledge_base.name)
                for knowledge_base in mounted[project.id]
            ],
        )
        for project in projects
    ]


def _project_read(session: Session, project: Project) -> ProjectRead:
    return _project_reads(session, [project])[0]


@router.get("", response_model=list[ProjectRead])
def get_projects(
    archived: bool = Query(default=False),
    session: Session = Depends(get_session),
) -> list[ProjectRead]:
    return _project_reads(session, list_projects(session, archived=archived))


@router.post("", response_model=ProjectRead, status_code=201)
def post_project(body: ProjectCreate, session: Session = Depends(get_session)) -> ProjectRead:
    try:
        project = create_project(session, body.root_path, body.name)
    except ProjectError as exc:
        _raise_http(exc)
    session.commit()
    session.refresh(project)
    return _project_read(session, project)


@router.patch("/{project_id}", response_model=ProjectRead)
def patch_project(
    project_id: str,
    body: ProjectUpdate,
    session: Session = Depends(get_session),
) -> ProjectRead:
    try:
        project = rename_project(session, project_id, body.name)
    except ProjectError as exc:
        _raise_http(exc)
    session.commit()
    session.refresh(project)
    return _project_read(session, project)


@router.post("/{project_id}/archive", response_model=ProjectRead)
def post_archive_project(
    project_id: str, session: Session = Depends(get_session)
) -> ProjectRead:
    try:
        project = archive_project(session, project_id)
    except ProjectError as exc:
        _raise_http(exc)
    session.commit()
    session.refresh(project)
    return _project_read(session, project)


@router.post("/{project_id}/restore", response_model=ProjectRead)
def post_restore_project(
    project_id: str, session: Session = Depends(get_session)
) -> ProjectRead:
    try:
        project = restore_project(session, project_id)
    except ProjectError as exc:
        _raise_http(exc)
    session.commit()
    session.refresh(project)
    return _project_read(session, project)


@router.delete("/{project_id}", status_code=204)
def delete_project(project_id: str, session: Session = Depends(get_session)) -> Response:
    try:
        permanently_delete_project(session, project_id)
    except ProjectError as exc:
        _raise_http(exc)
    session.commit()
    return Response(status_code=204)


@router.put("/{project_id}/knowledge-bases", response_model=ProjectRead)
def put_project_knowledge_bases(
    project_id: str,
    body: ProjectKnowledgeBasesUpdate,
    session: Session = Depends(get_session),
) -> ProjectRead:
    try:
        project = replace_knowledge_bases(session, project_id, body.knowledge_base_ids)
    except ProjectError as exc:
        _raise_http(exc)
    session.commit()
    session.refresh(project)
    return _project_read(session, project)


@router.get("/{project_id}/directories", response_model=ProjectDirectoryListing)
def get_project_directories(
    project_id: str,
    path: str = Query(default=".", min_length=1, max_length=1000),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    try:
        return browse_project_directories(session, project_id, path)
    except ProjectError as exc:
        _raise_http(exc)
