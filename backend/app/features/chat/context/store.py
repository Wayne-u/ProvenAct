from __future__ import annotations

import json

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.persistence.models import Conversation
from app.features.chat.context.models import (
    ContextArtifact,
    ContextFact,
    ContextGeneration,
    ContextSegment,
    ConversationBranch,
    ModelCallUsage,
    RunCheckpoint,
)
from app.features.chat.context.state import EMPTY_CONTEXT_STATE


def initialize_conversation_context(
    session: Session,
    conversation: Conversation,
    *,
    raw_message_ids: list[str] | None = None,
    next_message_seq: int = 1,
) -> ContextGeneration:
    if conversation.current_branch_id or conversation.current_generation_id:
        raise ValueError("会话上下文已经初始化")
    branch = ConversationBranch(conversation_id=conversation.id)
    session.add(branch)
    session.flush()
    generation = ContextGeneration(
        conversation_id=conversation.id,
        branch_id=branch.id,
        generation=1,
        reason="initial",
        raw_tail_message_ids_json=json.dumps(raw_message_ids or []),
        current_state_json=EMPTY_CONTEXT_STATE,
    )
    session.add(generation)
    session.flush()
    branch.current_generation_id = generation.id
    conversation.current_branch_id = branch.id
    conversation.current_generation_id = generation.id
    conversation.next_message_seq = next_message_seq
    return generation


def current_generation(session: Session, conversation: Conversation) -> ContextGeneration:
    generation = session.get(ContextGeneration, conversation.current_generation_id)
    if not generation or generation.conversation_id != conversation.id:
        raise RuntimeError("会话上下文指针无效")
    return generation


def delete_conversation_context(session: Session, conversation_id: str) -> None:
    session.execute(
        delete(ModelCallUsage).where(ModelCallUsage.conversation_id == conversation_id)
    )
    session.execute(
        delete(RunCheckpoint).where(RunCheckpoint.conversation_id == conversation_id)
    )
    session.execute(
        delete(ContextFact).where(ContextFact.conversation_id == conversation_id)
    )
    session.execute(
        delete(ContextSegment).where(ContextSegment.conversation_id == conversation_id)
    )
    session.execute(
        delete(ContextArtifact).where(ContextArtifact.conversation_id == conversation_id)
    )
    session.execute(
        delete(ContextGeneration).where(ContextGeneration.conversation_id == conversation_id)
    )
    session.execute(
        delete(ConversationBranch).where(
            ConversationBranch.conversation_id == conversation_id
        )
    )


def reset_conversation_context(session: Session, conversation: Conversation) -> None:
    delete_conversation_context(session, conversation.id)
    conversation.current_branch_id = None
    conversation.current_generation_id = None
    conversation.active_head_run_id = None
    conversation.context_revision += 1
    initialize_conversation_context(session, conversation)
