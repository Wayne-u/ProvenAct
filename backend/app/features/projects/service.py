from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...persistence.models import Conversation, KnowledgeBase, Message, utcnow
from ...runtime.workspace.paths import Workspace, WorkspacePathError
from ...runtime.workspace.snapshots import delete_workspace_snapshot_store
from ..chat.runs.models import (
    ACTIVE_RUN_STATUSES,
    ConversationPermissionGrant,
    ConversationRun,
)
from ..chat.runs.lifecycle import delete_conversation_runs
from .locking import claim_project_write
from .models import Project, ProjectKnowledgeBase


class ProjectError(ValueError):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def _active_run_id(session: Session, project_id: str) -> str | None:
    return session.scalar(
        select(ConversationRun.id)
        .join(Conversation, Conversation.id == ConversationRun.conversation_id)
        .where(
            Conversation.project_id == project_id,
            ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
        )
        .limit(1)
    )


def _root_key(workspace: Workspace) -> str:
    return str(workspace.root).casefold()


def _open_root(root_path: str) -> Workspace:
    try:
        return Workspace.open(root_path)
    except WorkspacePathError as exc:
        raise ProjectError(422, "invalid_project_root", str(exc)) from exc


def _active(project: Project) -> Project:
    if project.archived_at is not None:
        raise ProjectError(409, "project_archived", "项目已归档，请先恢复")
    return project


def require_project(session: Session, project_id: str) -> Project:
    project = session.get(Project, project_id)
    if not project:
        raise ProjectError(404, "project_not_found", "项目不存在")
    return project


def require_project_settings_write(session: Session, project_id: str) -> Project:
    project = claim_project_write(session, project_id)
    if not project:
        raise ProjectError(404, "project_not_found", "项目不存在")
    project = _active(project)
    if _active_run_id(session, project_id):
        raise ProjectError(409, "project_run_active", "活动运行期间不能修改项目设置")
    return project


def list_projects(session: Session, *, archived: bool) -> list[Project]:
    condition = Project.archived_at.is_not(None) if archived else Project.archived_at.is_(None)
    return list(session.scalars(select(Project).where(condition).order_by(Project.updated_at.desc())))


def create_project(session: Session, root_path: str, name: str | None) -> Project:
    workspace = _open_root(root_path)
    root_key = _root_key(workspace)
    existing = session.scalar(select(Project).where(Project.root_key == root_key))
    if existing:
        if existing.archived_at is not None:
            raise ProjectError(
                409,
                "project_archived",
                "该目录对应的项目已归档，请恢复原项目",
            )
        raise ProjectError(409, "project_exists", "该目录已经是一个项目")
    project_name = name or workspace.root.name or workspace.root.drive or str(workspace.root)
    if len(project_name) > 160:
        raise ProjectError(422, "project_name_too_long", "项目名称不能超过 160 个字符")
    project = Project(
        name=project_name,
        root_path=str(workspace.root),
        root_key=root_key,
    )
    session.add(project)
    session.flush()
    return project


def rename_project(session: Session, project_id: str, name: str) -> Project:
    project = claim_project_write(session, project_id)
    if not project:
        raise ProjectError(404, "project_not_found", "项目不存在")
    project.name = name
    session.flush()
    return project


def archive_project(session: Session, project_id: str) -> Project:
    project = claim_project_write(session, project_id)
    if not project:
        raise ProjectError(404, "project_not_found", "项目不存在")
    if _active_run_id(session, project_id):
        raise ProjectError(409, "project_run_active", "请先结束或取消项目中的活动运行")
    if project.archived_at is None:
        conversation_ids = select(Conversation.id).where(
            Conversation.project_id == project_id
        )
        session.execute(
            delete(ConversationPermissionGrant).where(
                ConversationPermissionGrant.conversation_id.in_(conversation_ids)
            )
        )
        project.archived_at = utcnow()
        session.flush()
    return project


def restore_project(session: Session, project_id: str) -> Project:
    project = claim_project_write(session, project_id)
    if not project:
        raise ProjectError(404, "project_not_found", "项目不存在")
    if project.archived_at is None:
        return project
    workspace = _open_root(project.root_path)
    if _root_key(workspace) != project.root_key:
        raise ProjectError(409, "project_root_changed", "项目目录指向已发生变化")
    project.archived_at = None
    session.flush()
    return project


def permanently_delete_project(session: Session, project_id: str) -> None:
    project = claim_project_write(session, project_id)
    if not project:
        raise ProjectError(404, "project_not_found", "项目不存在")
    if project.archived_at is None:
        raise ProjectError(409, "project_not_archived", "只能永久删除已归档项目")
    conversation_ids = list(
        session.scalars(
            select(Conversation.id).where(Conversation.project_id == project_id)
        )
    )
    delete_conversation_runs(session, conversation_ids)
    if conversation_ids:
        session.execute(
            delete(ConversationPermissionGrant).where(
                ConversationPermissionGrant.conversation_id.in_(conversation_ids)
            )
        )
        session.execute(
            delete(Message).where(Message.conversation_id.in_(conversation_ids))
        )
        session.execute(
            delete(Conversation).where(Conversation.id.in_(conversation_ids))
        )
    delete_workspace_snapshot_store(
        project.root_path,
        get_settings().workspace_snapshot_dir,
    )
    session.delete(project)
    session.flush()


def replace_knowledge_bases(
    session: Session,
    project_id: str,
    knowledge_base_ids: list[str],
) -> Project:
    project = claim_project_write(session, project_id)
    if not project:
        raise ProjectError(404, "project_not_found", "项目不存在")
    project = _active(project)
    current_ids = set(
        session.scalars(
            select(ProjectKnowledgeBase.knowledge_base_id).where(
                ProjectKnowledgeBase.project_id == project_id
            )
        )
    )
    if current_ids != set(knowledge_base_ids) and _active_run_id(session, project_id):
        raise ProjectError(409, "project_run_active", "活动运行期间不能修改知识库挂载")
    if knowledge_base_ids:
        existing_ids = set(
            session.scalars(
                select(KnowledgeBase.id).where(KnowledgeBase.id.in_(knowledge_base_ids))
            )
        )
        missing = [item for item in knowledge_base_ids if item not in existing_ids]
        if missing:
            raise ProjectError(422, "knowledge_base_not_found", "挂载的知识库不存在")
    session.execute(
        delete(ProjectKnowledgeBase).where(ProjectKnowledgeBase.project_id == project_id)
    )
    session.add_all(
        ProjectKnowledgeBase(project_id=project_id, knowledge_base_id=knowledge_base_id)
        for knowledge_base_id in knowledge_base_ids
    )
    project.updated_at = utcnow()
    session.flush()
    return project


def mounted_knowledge_bases(
    session: Session, project_ids: list[str]
) -> dict[str, list[KnowledgeBase]]:
    result = {project_id: [] for project_id in project_ids}
    if not project_ids:
        return result
    rows = session.execute(
        select(ProjectKnowledgeBase.project_id, KnowledgeBase)
        .join(KnowledgeBase, KnowledgeBase.id == ProjectKnowledgeBase.knowledge_base_id)
        .where(ProjectKnowledgeBase.project_id.in_(project_ids))
        .order_by(KnowledgeBase.name)
    )
    for project_id, knowledge_base in rows:
        result[project_id].append(knowledge_base)
    return result


def browse_project_directories(
    session: Session, project_id: str, relative_path: str
) -> dict[str, object]:
    project = _active(require_project(session, project_id))
    workspace = _open_root(project.root_path)
    if _root_key(workspace) != project.root_key:
        raise ProjectError(409, "project_root_changed", "项目目录指向已发生变化")
    try:
        current = workspace.resolve(relative_path)
    except WorkspacePathError as exc:
        raise ProjectError(422, "invalid_project_path", str(exc)) from exc
    if not current.is_dir():
        raise ProjectError(422, "invalid_project_path", "浏览路径不是目录")
    try:
        children = sorted(current.iterdir(), key=lambda item: item.name.casefold())
    except OSError as exc:
        raise ProjectError(422, "project_path_unavailable", "目录不可访问") from exc
    directories: list[dict[str, str]] = []
    for child in children:
        try:
            if (
                Workspace.is_sensitive(child.name)
                or child.is_symlink()
                or child.is_junction()
                or not child.is_dir()
            ):
                continue
        except OSError:
            continue
        directories.append({"name": child.name, "path": workspace.relative(child)})
    return {
        "path": workspace.relative(current),
        "parent": None if current == workspace.root else workspace.relative(current.parent),
        "directories": directories,
    }
