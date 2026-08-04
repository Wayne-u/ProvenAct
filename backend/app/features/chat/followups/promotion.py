from __future__ import annotations

import json
import logging

from sqlalchemy import select

from app.features.chat.api.schemas import RunCreate
from app.features.chat.context.compaction import maintain_context
from app.features.chat.followups.models import ConversationFollowUp
from app.features.chat.followups.service import followup_attachments, lock_conversation
from app.features.chat.runs.lifecycle import create_conversation_run
from app.features.chat.runs.models import ACTIVE_RUN_STATUSES, ConversationRun
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, utcnow


logger = logging.getLogger(__name__)


def _pending_candidates(limit: int) -> list[str]:
    if limit <= 0:
        return []
    with SessionLocal() as session:
        items = list(
            session.scalars(
                select(ConversationFollowUp)
                .join(Conversation, Conversation.id == ConversationFollowUp.conversation_id)
                .where(
                    Conversation.archived_at.is_(None),
                    ConversationFollowUp.mode == "queue",
                    ConversationFollowUp.status == "pending",
                    ConversationFollowUp.target_run_id.is_(None),
                    ~ConversationFollowUp.conversation_id.in_(
                        select(ConversationFollowUp.conversation_id).where(
                            ConversationFollowUp.status == "editing"
                        )
                    ),
                    ~ConversationFollowUp.conversation_id.in_(
                        select(ConversationRun.conversation_id).where(
                            ConversationRun.status.in_(ACTIVE_RUN_STATUSES)
                        )
                    ),
                )
                .order_by(ConversationFollowUp.created_at, ConversationFollowUp.queue_position)
            )
        )
    conversations: list[str] = []
    for item in items:
        if item.conversation_id not in conversations:
            conversations.append(item.conversation_id)
        if len(conversations) >= limit:
            break
    return conversations


def _oldest_pending(session, conversation_id: str) -> ConversationFollowUp | None:
    return session.scalar(
        select(ConversationFollowUp)
        .where(
            ConversationFollowUp.conversation_id == conversation_id,
            ConversationFollowUp.mode == "queue",
            ConversationFollowUp.status == "pending",
            ConversationFollowUp.target_run_id.is_(None),
        )
        .order_by(ConversationFollowUp.queue_position)
        .limit(1)
    )


def _run_body(item: ConversationFollowUp) -> RunCreate:
    return RunCreate.model_validate(
        {
            "content": item.content,
            "chat_profile_id": item.model_profile_id,
            "thinking_effort": item.thinking_effort,
            "permission_mode": item.permission_mode,
            "agent_mode": item.agent_mode,
            "requested_skill": item.requested_skill,
            "skill_arguments": item.skill_arguments,
            "references": json.loads(item.references_json),
        }
    )


async def _promote_conversation(conversation_id: str) -> bool:
    with SessionLocal() as session:
        item = _oldest_pending(session, conversation_id)
        if not item:
            return False
        body = _run_body(item)
        labels = [
            f"[Attachment #{attachment.ordinal}] {attachment.display_name}"
            for attachment in followup_attachments(session, item.id)
        ]
        current_content = item.content.strip() or "\n".join(labels)
        followup_id = item.id
    await maintain_context(
        conversation_id,
        current_content=current_content,
        references=body.references,
        profile_id=body.chat_profile_id,
        requested_skill=body.requested_skill,
        skill_arguments=body.skill_arguments,
    )
    with SessionLocal() as session:
        conversation = lock_conversation(session, conversation_id)
        item = _oldest_pending(session, conversation_id)
        editing = session.scalar(
            select(ConversationFollowUp.id).where(
                ConversationFollowUp.conversation_id == conversation_id,
                ConversationFollowUp.status == "editing",
            )
        )
        active = session.scalar(
            select(ConversationRun.id).where(
                ConversationRun.conversation_id == conversation_id,
                ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
            )
        )
        if not item or item.id != followup_id or editing or active:
            session.rollback()
            return False
        if conversation.current_branch_id != item.branch_id:
            session.rollback()
            return False
        run = create_conversation_run(
            session,
            conversation,
            _run_body(item),
            stored_attachments=followup_attachments(session, item.id),
            persist_configuration=False,
        )
        item.status = "consumed"
        item.promoted_run_id = run.id
        item.consumed_at = utcnow()
        item.updated_at = utcnow()
        session.commit()
        return True


async def promote_followups(limit: int) -> int:
    promoted = 0
    for conversation_id in _pending_candidates(limit):
        try:
            promoted += int(await _promote_conversation(conversation_id))
        except Exception:
            logger.exception(
                "Queued follow-up promotion failed",
                extra={"conversation_id": conversation_id},
            )
    return promoted
