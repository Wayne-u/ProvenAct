from __future__ import annotations

from sqlalchemy import select

from ...core.config import get_settings
from ...persistence.database import SessionLocal
from ...persistence.models import EMPTY_CONVERSATION_MEMORY, Conversation, Message
from .memory import complete_turns, messages_after_boundary


def prepare_conversation_history(
    conversation_id: str,
    current_message_id: str,
) -> tuple[list[Message], str]:
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        current = session.get(Message, current_message_id)
        if not conversation or not current:
            raise RuntimeError("对话历史不存在")
        previous = list(
            session.scalars(
                select(Message)
                .where(
                    Message.conversation_id == conversation.id,
                    Message.created_at < current.created_at,
                )
                .order_by(Message.created_at)
            )
        )
        pending = messages_after_boundary(previous, conversation.memory_until_message_id)
        recent = complete_turns(pending)[-get_settings().chat_recent_turns :]
        memory = conversation.memory_json
    return (
        [message for turn in recent for message in turn],
        memory if memory != EMPTY_CONVERSATION_MEMORY else "",
    )
