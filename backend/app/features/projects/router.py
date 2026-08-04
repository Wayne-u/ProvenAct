from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...persistence.database import get_session
from app.core.os_integration import reveal_in_file_manager
from app.runtime.workspace.locks import workspace_lock
from .models import Project
from .schemas import (
    MountedKnowledgeBaseRead,
    ProjectCreate,
    ProjectDirectoryListing,
    ProjectKnowledgeBasesUpdate,
    ProjectRead,
    ProjectShellPolicyRead,
    ProjectShellPolicyUpdate,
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
    require_project,
    require_project_settings_write,
    rename_project,
    replace_knowledge_bases,
    restore_project,
)
from app.features.chat.attachments import (
    cleanup_unreferenced_blobs,
    conversation_storage_keys,
)
from app.persistence.models import Conversation
from .shell_policy import (
    POLICY_RELATIVE_PATH,
    ShellPolicyFileError,
    ShellPolicySnapshot,
    delete_shell_policy,
    load_shell_policy,
    save_shell_policy,
)


router = APIRouter(prefix="/projects", tags=["projects"])


def _raise_http(exc: ProjectError) -> None:
    raise HTTPException(
        exc.status_code,
        {"code": exc.code, "message": str(exc)},
    ) from exc


def _raise_policy_http(exc: ShellPolicyFileError) -> None:
    raise HTTPException(
        exc.status_code,
        {"code": exc.code, "message": str(exc)},
    ) from exc


def _shell_policy_read(snapshot: ShellPolicySnapshot) -> ProjectShellPolicyRead:
    return ProjectShellPolicyRead(
        path=POLICY_RELATIVE_PATH,
        source=snapshot.source,
        status=snapshot.status,
        raw=snapshot.raw,
        file_sha256=snapshot.file_sha256,
        policy_hash=snapshot.policy_hash,
        policy=snapshot.policy,
        errors=list(snapshot.errors),
    )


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


@router.post("/{project_id}/reveal", status_code=204)
def reveal_project(
    project_id: str,
    session: Session = Depends(get_session),
) -> Response:
    try:
        project = require_project(session, project_id)
        reveal_in_file_manager(Path(project.root_path))
    except ProjectError as exc:
        _raise_http(exc)
    except OSError as exc:
        raise HTTPException(409, f"无法打开项目目录：{exc}") from exc
    return Response(status_code=204)


@router.delete("/{project_id}", status_code=204)
async def delete_project(project_id: str, session: Session = Depends(get_session)) -> Response:
    try:
        project = require_project(session, project_id)
    except ProjectError as exc:
        _raise_http(exc)
    async with workspace_lock(Path(project.root_path)):
        conversation_ids = list(
            session.scalars(select(Conversation.id).where(Conversation.project_id == project_id))
        )
        storage_keys = conversation_storage_keys(session, conversation_ids)
        try:
            permanently_delete_project(session, project_id)
        except ProjectError as exc:
            _raise_http(exc)
    session.commit()
    cleanup_unreferenced_blobs(session, storage_keys)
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


@router.get("/{project_id}/shell-policy", response_model=ProjectShellPolicyRead)
def get_project_shell_policy(
    project_id: str,
    session: Session = Depends(get_session),
) -> ProjectShellPolicyRead:
    try:
        project = require_project(session, project_id)
        return _shell_policy_read(load_shell_policy(project))
    except ProjectError as exc:
        _raise_http(exc)
    except ShellPolicyFileError as exc:
        _raise_policy_http(exc)


@router.put("/{project_id}/shell-policy", response_model=ProjectShellPolicyRead)
def put_project_shell_policy(
    project_id: str,
    body: ProjectShellPolicyUpdate,
    session: Session = Depends(get_session),
) -> ProjectShellPolicyRead:
    try:
        project = require_project_settings_write(session, project_id)
        snapshot = save_shell_policy(project, body.policy, body.expected_sha256)
    except ProjectError as exc:
        _raise_http(exc)
    except ShellPolicyFileError as exc:
        _raise_policy_http(exc)
    session.commit()
    return _shell_policy_read(snapshot)


@router.delete("/{project_id}/shell-policy", response_model=ProjectShellPolicyRead)
def delete_project_shell_policy(
    project_id: str,
    expected_sha256: str = Query(default="", max_length=64),
    session: Session = Depends(get_session),
) -> ProjectShellPolicyRead:
    if expected_sha256 and (
        len(expected_sha256) != 64
        or any(character not in "0123456789abcdef" for character in expected_sha256)
    ):
        raise HTTPException(422, "expected_sha256 必须为空或 64 位小写十六进制")
    try:
        project = require_project_settings_write(session, project_id)
        snapshot = delete_shell_policy(project, expected_sha256)
    except ProjectError as exc:
        _raise_http(exc)
    except ShellPolicyFileError as exc:
        _raise_policy_http(exc)
    session.commit()
    return _shell_policy_read(snapshot)
