from __future__ import annotations

import asyncio
import hashlib
import json

from sqlalchemy import select

from app.core.config import get_settings
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message
from app.runtime.workspace.locks import workspace_lock
from app.runtime.workspace.paths import Workspace
from app.runtime.workspace.snapshots import WorkspaceSnapshot, WorkspaceSnapshotStore
from app.features.projects.models import Project
from app.features.chat.context.models import RunCheckpoint
from app.features.chat.context.memory import context_digest
from app.features.chat.runs.models import ConversationRun, WorkspacePatch


TERMINAL_RUN_STATUSES = {"succeeded", "failed", "canceled"}


def workspace_digest(snapshot: WorkspaceSnapshot) -> str:
    payload = [
        (path, entry.kind, entry.sha256, entry.size, entry.mode)
        for path, entry in sorted(snapshot.entries.items(), key=lambda item: item[0].casefold())
    ]
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


async def create_terminal_checkpoint(run_id: str) -> RunCheckpoint | None:
    with SessionLocal() as session:
        if session.scalar(select(RunCheckpoint).where(RunCheckpoint.run_id == run_id)):
            return None
        run = session.get(ConversationRun, run_id)
        conversation = session.get(Conversation, run.conversation_id) if run else None
        project = session.get(Project, conversation.project_id) if conversation else None
        assistant = session.get(Message, run.assistant_message_id) if run else None
        if (
            not run
            or run.status not in TERMINAL_RUN_STATUSES
            or not run.generation_id
            or not conversation
            or not project
            or not assistant
        ):
            return None
        workspace = Workspace.reopen(run.workspace_root)
        if workspace.root != Workspace.reopen(project.root_path).root:
            raise RuntimeError("检查点工作区与项目目录不一致")
        checkpoint_values = {
            "conversation_id": conversation.id,
            "run_id": run.id,
            "branch_id": run.branch_id,
            "generation_id": run.generation_id,
            "active_head_run_id": run.id,
            "message_seq": assistant.seq,
            "model_profile_id": run.model_profile_id,
            "thinking_effort": run.thinking_effort,
            "scope_json": run.scope_json,
            "workspace_root": run.workspace_root,
            "context_digest": context_digest(
                generation_id=run.generation_id,
                message_seq=assistant.seq,
                tail_json=run.context_tail_json,
                handoff_json=run.context_handoff_json,
            ),
            "context_revision": conversation.context_revision,
        }

    async with workspace_lock(workspace.root):
        store = WorkspaceSnapshotStore(workspace, get_settings().workspace_snapshot_dir)
        snapshot = await asyncio.to_thread(store.capture)

    with SessionLocal() as session:
        if session.scalar(select(RunCheckpoint).where(RunCheckpoint.run_id == run_id)):
            return None
        run = session.get(ConversationRun, run_id)
        if not run or run.status not in TERMINAL_RUN_STATUSES:
            return None
        changed_paths = list(
            session.scalars(
                select(WorkspacePatch.path)
                .where(WorkspacePatch.run_id == run_id)
                .distinct()
                .order_by(WorkspacePatch.path)
            )
        )
        checkpoint = RunCheckpoint(
            **checkpoint_values,
            workspace_tree_id=snapshot.tree_id,
            workspace_digest=workspace_digest(snapshot),
            changed_paths_json=json.dumps(changed_paths, ensure_ascii=False),
        )
        session.add(checkpoint)
        session.commit()
        session.refresh(checkpoint)
        return checkpoint
