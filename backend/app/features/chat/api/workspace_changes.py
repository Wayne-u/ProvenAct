from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.persistence.database import get_session
from app.persistence.models import Conversation, Message, utcnow
from app.runtime.workspace.locks import workspace_lock
from app.runtime.workspace.paths import Workspace, WorkspacePathError
from app.runtime.workspace.snapshots import WorkspaceSnapshotStore
from app.features.projects.models import Project
from app.features.chat.runs.models import (
    ACTIVE_RUN_STATUSES,
    ConversationRun,
    ToolExecution,
    WorkspacePatch,
)
from app.features.chat.context.models import ContextGeneration, RunCheckpoint
from app.features.chat.runs.checkpoints import (
    create_terminal_checkpoint,
    verify_checkpoint_context,
)
from app.features.chat.context.rollback import (
    apply_context_rollback,
    record_revert_correction,
)
from app.features.chat.context.forking import fork_from_checkpoint
from app.features.chat.api.presenters import (
    TERMINAL_STATUSES,
    active_project_run,
    run_read,
)
from app.features.chat.runs.events import add_event
from app.features.chat.runs.lifecycle import claim_run_project_write
from app.features.chat.attachments import cleanup_unreferenced_blobs
from app.features.chat.followups.service import clear_unconsumed_followups
from app.features.chat.api.schemas import (
    ConversationRunRead,
    WorkspaceChangeRead,
    WorkspaceChangesRead,
    RunRollbackCreate,
    RunRollbackRead,
    RunForkRead,
    RunCheckpointRead,
)
from app.features.chat.workspace.revert import (
    WorkspaceRevertConflict,
    aggregate_workspace_patches,
    prepare_workspace_snapshot_reversion,
    prepare_workspace_reversion,
    revertable_change_count,
    workspace_line_changes_by_run,
)


router = APIRouter(tags=["conversation-runs"])
logger = logging.getLogger(__name__)


def _context_reconciliation_paths(patches: list[WorkspacePatch]) -> list[str]:
    return list(
        dict.fromkeys(patch.path for patch in patches if patch.content_kind == "text")
    )


async def _run_checkpoint(session: Session, run: ConversationRun) -> RunCheckpoint | None:
    checkpoint = session.scalar(select(RunCheckpoint).where(RunCheckpoint.run_id == run.id))
    if checkpoint or run.status not in TERMINAL_STATUSES:
        return checkpoint
    await create_terminal_checkpoint(run.id)
    session.expire_all()
    return session.scalar(select(RunCheckpoint).where(RunCheckpoint.run_id == run.id))


@router.get(
    "/conversations/{conversation_id}/checkpoints",
    response_model=list[RunCheckpointRead],
)
async def list_run_checkpoints(
    conversation_id: str,
    session: Session = Depends(get_session),
):
    conversation = session.scalar(
        select(Conversation)
        .join(Project, Project.id == Conversation.project_id)
        .where(
            Conversation.id == conversation_id,
            Conversation.archived_at.is_(None),
            Project.archived_at.is_(None),
        )
    )
    if not conversation:
        raise HTTPException(404, "对话不存在或项目已归档")
    head = (
        session.get(ConversationRun, conversation.active_head_run_id)
        if conversation.active_head_run_id
        else None
    )
    if head and head.status in TERMINAL_STATUSES:
        await _run_checkpoint(session, head)
        session.expire_all()
        conversation = session.get(Conversation, conversation_id)
    rows = list(
        session.execute(
            select(RunCheckpoint, ConversationRun, Message)
            .join(ConversationRun, ConversationRun.id == RunCheckpoint.run_id)
            .join(Message, Message.id == ConversationRun.user_message_id)
            .where(
                RunCheckpoint.conversation_id == conversation_id,
                RunCheckpoint.branch_id == conversation.current_branch_id,
                ConversationRun.status.in_(TERMINAL_STATUSES),
            )
            .order_by(Message.seq.desc())
        )
    )
    run_ids = [run.id for _checkpoint, run, _message in rows]
    patches = list(
        session.scalars(select(WorkspacePatch).where(WorkspacePatch.run_id.in_(run_ids)))
    ) if run_ids else []
    patches_by_run = {run_id: [] for run_id in run_ids}
    for patch in patches:
        patches_by_run[patch.run_id].append(patch)
    changes_by_run = {
        run_id: aggregate_workspace_patches(run_patches)
        for run_id, run_patches in patches_by_run.items()
    }
    line_changes: dict[str, tuple[int, int]] = {}
    if rows:
        workspace = _run_workspace(session, rows[0][1])
        store = WorkspaceSnapshotStore(
            workspace,
            get_settings().workspace_snapshot_dir,
        )
        line_changes = await asyncio.to_thread(
            workspace_line_changes_by_run,
            store,
            changes_by_run,
        )
    return [
        RunCheckpointRead(
            run_id=run.id,
            run_kind=run.run_kind,
            status=run.status,
            prompt=message.content or "附件消息",
            generation=session.get(ContextGeneration, checkpoint.generation_id).generation,
            workspace_change_count=len(changes_by_run[run.id]),
            added_lines=line_changes[run.id][0],
            deleted_lines=line_changes[run.id][1],
            changed_paths=json.loads(checkpoint.changed_paths_json),
            is_current=run.id == conversation.active_head_run_id,
            created_at=message.created_at,
        )
        for checkpoint, run, message in rows
    ]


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
async def get_workspace_changes(run_id: str, session: Session = Depends(get_session)):
    run = active_project_run(session, run_id)
    rows = list(
        session.execute(
            select(WorkspacePatch, ToolExecution.tool_name)
            .join(ToolExecution, ToolExecution.id == WorkspacePatch.tool_execution_id)
            .where(WorkspacePatch.run_id == run.id)
            .order_by(WorkspacePatch.created_at, WorkspacePatch.id)
        )
    )
    patches = [patch for patch, _tool_name in rows]
    tool_names = {patch.tool_execution_id: tool_name for patch, tool_name in rows}
    aggregated = aggregate_workspace_patches(patches)
    added_lines, deleted_lines = 0, 0
    if any(change.is_text for change in aggregated):
        workspace = _run_workspace(session, run)
        store = WorkspaceSnapshotStore(workspace, get_settings().workspace_snapshot_dir)
        added_lines, deleted_lines = (await asyncio.to_thread(
            workspace_line_changes_by_run,
            store,
            {run.id: aggregated},
        ))[run.id]
    changes = [
        WorkspaceChangeRead(
            id=change.last.id,
            tool_execution_id=change.last.tool_execution_id,
            tool_name=tool_names[change.last.tool_execution_id],
            path=change.path,
            change_type=(
                "created"
                if change.first.before_size is None
                else "deleted"
                if change.last.after_size is None
                else "modified"
            ),
            content_kind="text" if change.is_text else "metadata",
            revertable=change.revertable,
            before_sha256=change.first.before_sha256,
            after_sha256=change.last.after_sha256,
            before_size=change.first.before_size,
            after_size=change.last.after_size,
            created_at=change.last.created_at,
        )
        for change in aggregated
    ]
    return WorkspaceChangesRead(
        run_id=run.id,
        changes=changes,
        source_change_count=revertable_change_count(patches),
        metadata_change_count=sum(not item.is_text for item in aggregated),
        added_lines=added_lines,
        deleted_lines=deleted_lines,
        notice="构建目录和二进制只记录元数据，不参与源码回退。",
    )


@router.post("/runs/{run_id}/workspace-revert", response_model=ConversationRunRead)
async def revert_workspace_changes(
    run_id: str,
    session: Session = Depends(get_session),
):
    run = active_project_run(session, run_id)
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
            run.code_validation_stale = True
            conversation = session.get(Conversation, run.conversation_id)
            generation = (
                session.get(ContextGeneration, conversation.current_generation_id)
                if conversation
                else None
            )
            if not conversation or not generation:
                raise RuntimeError("源码回退缺少当前上下文 Generation")
            record_revert_correction(
                session,
                conversation,
                generation,
                mode="code",
                paths=_context_reconciliation_paths(patches),
            )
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


@router.post("/runs/{run_id}/rollback", response_model=RunRollbackRead)
async def rollback_to_run(
    run_id: str,
    body: RunRollbackCreate,
    session: Session = Depends(get_session),
):
    run = active_project_run(session, run_id)
    checkpoint = await _run_checkpoint(session, run)
    workspace = _run_workspace(session, run)
    async with workspace_lock(workspace.root):
        if not claim_run_project_write(session, run.id):
            session.rollback()
            raise HTTPException(409, "运行所属项目不可用")
        session.refresh(run)
        conversation = session.get(Conversation, run.conversation_id)
        if run.status not in TERMINAL_STATUSES or not checkpoint:
            raise HTTPException(409, "该终态运行没有可用检查点")
        verify_checkpoint_context(session, checkpoint)
        if run.branch_id != conversation.current_branch_id:
            raise HTTPException(409, "只能回滚当前活动分支")
        active = session.scalar(
            select(ConversationRun).where(
                ConversationRun.conversation_id == conversation.id,
                ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
            )
        )
        if active:
            raise HTTPException(409, "当前会话仍有运行中的任务")
        later_runs = list(
            session.scalars(
                select(ConversationRun)
                .join(Message, Message.id == ConversationRun.assistant_message_id)
                .where(
                    ConversationRun.conversation_id == conversation.id,
                    ConversationRun.branch_id == conversation.current_branch_id,
                    Message.seq > checkpoint.message_seq,
                )
                .order_by(Message.seq)
            )
        )
        later_ids = [item.id for item in later_runs]
        patches = (
            list(
                session.scalars(
                    select(WorkspacePatch)
                    .where(WorkspacePatch.run_id.in_(later_ids))
                    .order_by(WorkspacePatch.created_at, WorkspacePatch.id)
                )
            )
            if later_ids
            else []
        )
        reversion = None
        followup_storage_keys: set[str] = set()
        workspace_reverted = False
        affected_paths = _context_reconciliation_paths(patches)
        if body.mode == "both":
            try:
                reversion = prepare_workspace_snapshot_reversion(
                    workspace, checkpoint.workspace_tree_id
                )
                reversion.apply()
                workspace_reverted = bool(reversion.operations)
            except WorkspaceRevertConflict as exc:
                session.rollback()
                raise HTTPException(
                    409,
                    {
                        "code": "workspace_rollback_conflict",
                        "message": str(exc),
                        "paths": exc.paths,
                    },
                ) from exc
        elif body.mode == "code" and revertable_change_count(patches):
            try:
                reversion = prepare_workspace_reversion(workspace, patches)
                reversion.apply()
                workspace_reverted = True
            except WorkspaceRevertConflict as exc:
                session.rollback()
                raise HTTPException(
                    409,
                    {
                        "code": "workspace_rollback_conflict",
                        "message": str(exc),
                        "paths": exc.paths,
                    },
                ) from exc
        try:
            if body.mode in {"code", "both"}:
                for item in later_runs:
                    item.code_validation_stale = True
            if body.mode in {"context", "both"}:
                generation = apply_context_rollback(session, conversation, checkpoint)
                followup_storage_keys = clear_unconsumed_followups(
                    session, conversation.id
                )
            else:
                generation = session.get(ContextGeneration, conversation.current_generation_id)
            if body.mode == "code" and workspace_reverted:
                generation = record_revert_correction(
                    session,
                    conversation,
                    generation,
                    mode="code",
                    paths=affected_paths,
                )
            elif body.mode == "context":
                generation = record_revert_correction(
                    session,
                    conversation,
                    generation,
                    mode="context",
                    paths=affected_paths,
                )
            store = WorkspaceSnapshotStore(
                workspace,
                get_settings().workspace_snapshot_dir,
            )
            current_snapshot = await asyncio.to_thread(store.capture)
            consistent = current_snapshot.tree_id == checkpoint.workspace_tree_id
            session.commit()
        except Exception:
            session.rollback()
            if reversion:
                reversion.rollback()
            raise
        if reversion:
            reversion.finalize()
        cleanup_unreferenced_blobs(session, followup_storage_keys)
        return RunRollbackRead(
            mode=body.mode,
            checkpoint_id=checkpoint.id,
            branch_id=conversation.current_branch_id,
            generation=generation.generation,
            workspace_reverted=workspace_reverted,
            code_validation_invalidated=(len(later_runs) if body.mode in {"code", "both"} else 0),
            context_workspace_consistent=consistent,
        )


@router.post("/runs/{run_id}/fork", response_model=RunForkRead)
async def fork_run(
    run_id: str,
    session: Session = Depends(get_session),
):
    run = active_project_run(session, run_id)
    checkpoint = await _run_checkpoint(session, run)
    workspace = _run_workspace(session, run)
    async with workspace_lock(workspace.root):
        if not claim_run_project_write(session, run.id):
            session.rollback()
            raise HTTPException(409, "运行所属项目不可用")
        conversation = session.get(Conversation, run.conversation_id)
        if run.status not in TERMINAL_STATUSES or not checkpoint or not conversation:
            raise HTTPException(409, "该终态运行没有可用检查点")
        verify_checkpoint_context(session, checkpoint)
        store = WorkspaceSnapshotStore(
            workspace,
            get_settings().workspace_snapshot_dir,
        )
        snapshot = await asyncio.to_thread(store.capture)
        consistent = snapshot.tree_id == checkpoint.workspace_tree_id
        materialized = fork_from_checkpoint(
            session,
            conversation,
            checkpoint,
            workspace_consistent=consistent,
        )
        try:
            session.commit()
        except Exception:
            session.rollback()
            materialized.discard_artifacts()
            raise
        fork = materialized.conversation
        session.refresh(fork)
        return RunForkRead(conversation=fork, workspace_consistent=consistent)
