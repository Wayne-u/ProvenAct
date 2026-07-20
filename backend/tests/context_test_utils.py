from sqlalchemy.orm import Session

from app.features.chat.context.store import initialize_conversation_context
from app.persistence.models import Conversation, Message


def activate_conversation(session: Session, conversation: Conversation) -> Conversation:
    session.add(conversation)
    session.flush()
    initialize_conversation_context(session, conversation)
    session.flush()
    return conversation


def message_pair(
    conversation: Conversation,
    user_content: str,
    *,
    assistant_content: str = "",
    assistant_status: str = "succeeded",
    start_seq: int = 1,
) -> tuple[Message, Message]:
    conversation.next_message_seq = max(conversation.next_message_seq, start_seq + 2)
    return (
        Message(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            seq=start_seq,
            role="user",
            content=user_content,
        ),
        Message(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            seq=start_seq + 1,
            role="assistant",
            content=assistant_content,
            status=assistant_status,
        ),
    )
