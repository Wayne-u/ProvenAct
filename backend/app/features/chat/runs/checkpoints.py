from __future__ import annotations

import asyncio
import hashlib
import json

from sqlalchemy import func, select

from app.core.config import get_settings
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message
from app.runtime.workspace.locks import workspace_lock
from app.runtime.workspace.paths import Workspace
from app.runtime.workspace.snapshots import WorkspaceSnapshot, WorkspaceSnapshotStore
from app.features.projects.models import Project
from app.features.chat.context.models import ContextGeneration, RunCheckpoint
from app.features.chat.context.history import GenerationHistoryProjection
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


def generation_context_json(generation: ContextGeneration) -> str:
    return json.dumps(
        {
            "generation": generation.generation,
            "compacted_through_seq": generation.compacted_through_seq,
            "current_state": json.loads(generation.current_state_json),
            "rollup": json.loads(generation.rollup_json),
            "active_fact_ids": json.loads(generation.active_fact_ids_json),
            "segment_ids": json.loads(generation.segment_ids_json),
            "anchor_message_ids": json.loads(generation.anchor_message_ids_json),
            "raw_tail_message_ids": json.loads(generation.raw_tail_message_ids_json),
            "history_projection": json.loads(generation.history_projection_json),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def checkpoint_context_digest(
    session,
    checkpoint: RunCheckpoint,
) -> str:
    run = session.get(ConversationRun, checkpoint.run_id)
    generation = session.get(ContextGeneration, checkpoint.generation_id)
    if not run or not generation:
        raise RuntimeError("检查点上下文数据不存在")
    return context_digest(
        generation_id=generation.id,
        message_seq=checkpoint.message_seq,
        generation_context_json=generation_context_json(generation),
        tail_json=run.context_tail_json,
        handoff_json=run.context_handoff_json,
    )


def verify_checkpoint_context(session, checkpoint: RunCheckpoint) -> None:
    if checkpoint_context_digest(session, checkpoint) != checkpoint.context_digest:
        raise RuntimeError("检查点上下文摘要不匹配")


def _checkpoint_generation(
    session,
    conversation: Conversation,
    run: ConversationRun,
    assistant: Message,
) -> ContextGeneration:
    source = session.get(ContextGeneration, run.generation_id)
    if not source or source.branch_id != run.branch_id:
        raise RuntimeError("运行的上下文 Generation 不存在")
    visible_ids = list(
        session.scalars(
            select(Message.id)
            .where(
                Message.conversation_id == conversation.id,
                Message.branch_id == run.branch_id,
                Message.seq > (source.compacted_through_seq or 0),
                Message.seq <= assistant.seq,
            )
            .order_by(Message.seq)
        )
    )
    visible_run_ids = set(
        session.scalars(
            select(ConversationRun.id)
            .join(Message, Message.id == ConversationRun.assistant_message_id)
            .where(
                ConversationRun.conversation_id == conversation.id,
                ConversationRun.branch_id == run.branch_id,
                Message.seq <= assistant.seq,
            )
        )
    )
    source_projection = GenerationHistoryProjection.model_validate_json(
        source.history_projection_json
    )
    projection = GenerationHistoryProjection(
        turns=[turn for turn in source_projection.turns if turn.run_id in visible_run_ids]
    )
    next_generation = (
        session.scalar(
            select(func.max(ContextGeneration.generation)).where(
                ContextGeneration.conversation_id == conversation.id,
                ContextGeneration.branch_id == run.branch_id,
            )
        )
        or 0
    ) + 1
    snapshot = ContextGeneration(
        conversation_id=conversation.id,
        branch_id=run.branch_id,
        generation=next_generation,
        parent_generation_id=source.id,
        source_run_id=source.source_run_id,
        source_group_seq=source.source_group_seq,
        reason="checkpoint",
        created_seq=assistant.seq,
        compacted_through_seq=source.compacted_through_seq,
        current_state_json=source.current_state_json,
        rollup_json=source.rollup_json,
        active_fact_ids_json=source.active_fact_ids_json,
        segment_ids_json=source.segment_ids_json,
        anchor_message_ids_json=source.anchor_message_ids_json,
        raw_tail_message_ids_json=json.dumps(visible_ids),
        history_projection_json=projection.model_dump_json(),
        stable_prefix_hash=source.stable_prefix_hash,
        rules_hash=source.rules_hash,
        tool_schema_hash=source.tool_schema_hash,
        model_profile_id=run.model_profile_id,
        before_tokens=source.before_tokens,
        after_tokens=source.after_tokens,
        trigger_tokens=source.trigger_tokens,
        target_tokens=source.target_tokens,
        target_ratio=source.target_ratio,
        actual_ratio=source.actual_ratio,
        protected_floor=source.protected_floor,
    )
    session.add(snapshot)
    session.flush()
    return snapshot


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
            "active_head_run_id": run.id,
            "message_seq": assistant.seq,
            "model_profile_id": run.model_profile_id,
            "thinking_effort": run.thinking_effort,
            "permission_mode": run.permission_mode,
            "scope_json": run.scope_json,
            "workspace_root": run.workspace_root,
        }

    async with workspace_lock(workspace.root):
        store = WorkspaceSnapshotStore(workspace, get_settings().workspace_snapshot_dir)
        snapshot = await asyncio.to_thread(store.capture)

    with SessionLocal() as session:
        if session.scalar(select(RunCheckpoint).where(RunCheckpoint.run_id == run_id)):
            return None
        run = session.get(ConversationRun, run_id)
        conversation = session.get(Conversation, run.conversation_id) if run else None
        assistant = session.get(Message, run.assistant_message_id) if run else None
        if not run or run.status not in TERMINAL_RUN_STATUSES or not conversation or not assistant:
            return None
        generation = _checkpoint_generation(session, conversation, run, assistant)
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
            generation_id=generation.id,
            context_digest=context_digest(
                generation_id=generation.id,
                message_seq=assistant.seq,
                generation_context_json=generation_context_json(generation),
                tail_json=run.context_tail_json,
                handoff_json=run.context_handoff_json,
            ),
            workspace_tree_id=snapshot.tree_id,
            workspace_digest=workspace_digest(snapshot),
            changed_paths_json=json.dumps(changed_paths, ensure_ascii=False),
            context_revision=conversation.context_revision,
        )
        session.add(checkpoint)
        session.commit()
        session.refresh(checkpoint)
        return checkpoint
