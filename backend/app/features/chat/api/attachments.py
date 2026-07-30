from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.features.chat.attachments import attachment_path
from app.features.projects.models import Project
from app.persistence.database import get_session
from app.persistence.models import Conversation, Message, MessageAttachment

router = APIRouter(tags=["chat-attachments"])


@router.get("/attachments/{attachment_id}/content")
def attachment_content(
    attachment_id: str,
    session: Session = Depends(get_session),
):
    attachment = session.scalar(
        select(MessageAttachment)
        .join(Message, Message.id == MessageAttachment.message_id)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .join(Project, Project.id == Conversation.project_id)
        .where(
            MessageAttachment.id == attachment_id,
            Project.archived_at.is_(None),
        )
    )
    if not attachment:
        raise HTTPException(404, "附件不存在")
    try:
        path = attachment_path(attachment)
    except RuntimeError as exc:
        raise HTTPException(410, str(exc)) from exc
    return FileResponse(
        path,
        media_type=attachment.mime_type,
        filename=attachment.display_name,
        content_disposition_type="inline",
    )
