from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...persistence.database import get_session
from ...persistence.models import Conversation, utcnow
from ...runtime.workspace.locks import workspace_lock
from ...runtime.workspace.paths import Workspace, WorkspacePathError
from ..projects.models import Project
from .models import ConversationRun, ToolExecution, WorkspacePatch
from .router import TERMINAL_STATUSES, _active_project_run, run_read
from .run_events import add_event
from .run_locking import claim_run_project_write
from .schemas import (
    ConversationRunRead,
    WorkspaceChangeRead,
    WorkspaceChangesRead,
)
from .workspace_revert import (
    WorkspaceRevertConflict,
    aggregate_workspace_patches,
    prepare_workspace_reversion,
    revertable_change_count,
)


router = APIRouter(tags=["conversation-runs"])
logger = logging.getLogger(__name__)


def _run_workspace(session: Session, run: ConversationRun) -> Workspace:
    conversation = session.get(Conversation, run.conversation_id)
    project = session.get(Project, conversation.project_id) if conversation else None
    if not project or project.archived_at is not None:
        raise HTTPException(409, "运行所属项目不可用")
    try:
        workspace = Workspace.reopen(project.root_path)
    except WorkspacePathError as exc:
        raise HTTPException(409, str(exc)) from exc
    if (
        str(workspace.root).casefold() != run.workspace_root.casefold()
        or str(workspace.root).casefold() != project.root_key
    ):
        raise HTTPException(409, "运行工作区与当前项目目录不一致")
    return workspace


@router.get("/runs/{run_id}/workspace-changes", response_model=WorkspaceChangesRead)
def get_workspace_changes(run_id: str, session: Session = Depends(get_session)):
    run = _active_project_run(session, run_id)
    rows = list(
        session.execute(
            select(WorkspacePatch, ToolExecution.tool_name)
            .join(ToolExecution, ToolExecution.id == WorkspacePatch.tool_execution_id)
            .where(WorkspacePatch.run_id == run.id)
            .order_by(WorkspacePatch.created_at, WorkspacePatch.id)
        )
    )
    changes = [
        WorkspaceChangeRead(
            id=patch.id,
            tool_execution_id=patch.tool_execution_id,
            tool_name=tool_name,
            path=patch.path,
            change_type=patch.change_type,
            content_kind=patch.content_kind,
            revertable=patch.content_kind == "text",
            before_sha256=patch.before_sha256,
            after_sha256=patch.after_sha256,
            before_size=patch.before_size,
            after_size=patch.after_size,
            created_at=patch.created_at,
        )
        for patch, tool_name in rows
    ]
    patches = [patch for patch, _tool_name in rows]
    aggregated = aggregate_workspace_patches(patches)
    return WorkspaceChangesRead(
        run_id=run.id,
        changes=changes,
        source_change_count=revertable_change_count(patches),
        metadata_change_count=sum(not item.is_text for item in aggregated),
        notice="构建目录和二进制只记录元数据，不参与源码回退。",
    )


@router.post("/runs/{run_id}/workspace-revert", response_model=ConversationRunRead)
async def revert_workspace_changes(
    run_id: str,
    session: Session = Depends(get_session),
):
    run = _active_project_run(session, run_id)
    workspace = _run_workspace(session, run)
    async with workspace_lock(workspace.root):
        if not claim_run_project_write(session, run.id):
            session.rollback()
            raise HTTPException(409, "运行所属项目不可用")
        session.refresh(run)
        if run.status not in TERMINAL_STATUSES:
            raise HTTPException(409, "仅终态运行可以回退源码改动")
        if run.reverted_at is not None:
            raise HTTPException(409, "该运行已经成功回退")
        patches = list(
            session.scalars(
                select(WorkspacePatch)
                .where(WorkspacePatch.run_id == run.id)
                .order_by(WorkspacePatch.created_at, WorkspacePatch.id)
            )
        )
        try:
            reversion = prepare_workspace_reversion(workspace, patches)
            reversion.apply()
        except WorkspaceRevertConflict as exc:
            session.rollback()
            raise HTTPException(
                409,
                {
                    "code": "workspace_revert_conflict",
                    "message": str(exc),
                    "paths": exc.paths,
                },
            ) from exc
        except ValueError as exc:
            session.rollback()
            raise HTTPException(409, str(exc)) from exc
        try:
            run.reverted_at = utcnow()
            add_event(
                session,
                run.id,
                "workspace_reverted",
                "运行源码改动已回退",
                detail="构建目录和二进制产物未参与回退。",
            )
            session.commit()
        except Exception:
            session.rollback()
            reversion.rollback()
            raise
        try:
            reversion.finalize()
        except OSError:
            logger.exception("Failed to remove committed workspace revert backups")
    session.refresh(run)
    return run_read(session, run)
