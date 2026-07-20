from __future__ import annotations

import json

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.persistence.models import Conversation, Message
from app.features.chat.context.models import ContextGeneration, ConversationBranch, RunCheckpoint
from app.features.chat.runs.models import ConversationRun


def apply_context_rollback(
    session: Session,
    conversation: Conversation,
    checkpoint: RunCheckpoint,
) -> ContextGeneration:
    if checkpoint.branch_id != conversation.current_branch_id:
        raise ValueError("只能回滚当前活动分支上的运行")
    source = session.get(ContextGeneration, checkpoint.generation_id)
    if not source or source.conversation_id != conversation.id:
        raise RuntimeError("检查点上下文代不存在")
    suffix_messages = list(
        session.scalars(
            select(Message).where(
                Message.conversation_id == conversation.id,
                Message.branch_id == conversation.current_branch_id,
                Message.seq > checkpoint.message_seq,
            )
        )
    )
    suffix_ids = {message.id for message in suffix_messages}
    suffix_runs = list(
        session.scalars(
            select(ConversationRun).where(
                ConversationRun.conversation_id == conversation.id,
                ConversationRun.branch_id == conversation.current_branch_id,
                ConversationRun.user_message_id.in_(suffix_ids),
            )
        )
    ) if suffix_ids else []
    if suffix_messages:
        inactive = ConversationBranch(
            conversation_id=conversation.id,
            parent_branch_id=conversation.current_branch_id,
            forked_from_checkpoint_id=checkpoint.id,
            head_run_id=conversation.active_head_run_id,
            current_generation_id=conversation.current_generation_id,
            label=f"rollback-after-{checkpoint.message_seq}",
        )
        session.add(inactive)
        session.flush()
        for message in suffix_messages:
            message.branch_id = inactive.id
        for run in suffix_runs:
            run.branch_id = inactive.id

    compacted_through = source.compacted_through_seq or 0
    raw_tail_ids = list(
        session.scalars(
            select(Message.id)
            .where(
                Message.conversation_id == conversation.id,
                Message.branch_id == conversation.current_branch_id,
                Message.seq > compacted_through,
                Message.seq <= checkpoint.message_seq,
            )
            .order_by(Message.seq)
        )
    )
    next_generation = (
        session.scalar(
            select(func.max(ContextGeneration.generation)).where(
                ContextGeneration.conversation_id == conversation.id,
                ContextGeneration.branch_id == conversation.current_branch_id,
            )
        )
        or 0
    ) + 1
    generation = ContextGeneration(
        conversation_id=conversation.id,
        branch_id=conversation.current_branch_id,
        generation=next_generation,
        parent_generation_id=source.id,
        reason="rollback",
        created_seq=checkpoint.message_seq,
        compacted_through_seq=source.compacted_through_seq,
        current_state_json=source.current_state_json,
        rollup_json=source.rollup_json,
        active_fact_ids_json=source.active_fact_ids_json,
        segment_ids_json=source.segment_ids_json,
        anchor_message_ids_json=source.anchor_message_ids_json,
        raw_tail_message_ids_json=json.dumps(raw_tail_ids),
        stable_prefix_hash=source.stable_prefix_hash,
        rules_hash=source.rules_hash,
        tool_schema_hash=source.tool_schema_hash,
        model_profile_id=checkpoint.model_profile_id,
        target_ratio=source.target_ratio,
        protected_floor=source.protected_floor,
    )
    session.add(generation)
    session.flush()
    revision = conversation.context_revision
    changed = session.execute(
        update(Conversation)
        .where(
            Conversation.id == conversation.id,
            Conversation.context_revision == revision,
        )
        .values(
            current_generation_id=generation.id,
            active_head_run_id=checkpoint.run_id,
            chat_profile_id=checkpoint.model_profile_id,
            thinking_enabled=checkpoint.thinking_effort != "off",
            thinking_effort=checkpoint.thinking_effort,
            context_revision=revision + 1,
        )
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        raise RuntimeError("回滚期间会话上下文已变化")
    branch = session.get(ConversationBranch, conversation.current_branch_id)
    if not branch:
        raise RuntimeError("活动分支不存在")
    branch.head_run_id = checkpoint.run_id
    branch.current_generation_id = generation.id
    return generation
