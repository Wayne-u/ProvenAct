from __future__ import annotations

from sqlalchemy import select

from ...persistence.database import SessionLocal
from ...persistence.models import EMPTY_CONVERSATION_MEMORY, Conversation, Message, ModelProfile


async def prepare_conversation_history(
    conversation_id: str,
    current_message_id: str,
    profile: ModelProfile,
) -> tuple[list[Message], str, dict[str, int]]:
    del profile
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
        memory = conversation.memory_json
    usage = {"input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0}
    return previous, memory if memory != EMPTY_CONVERSATION_MEMORY else "", usage
