from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.features.chat.api.presenters import TERMINAL_STATUSES, run_read
from app.features.chat.api.schemas import ManualShellCreate, RunAccepted
from app.features.chat.context.models import RunCheckpoint
from app.features.chat.runs.checkpoints import create_terminal_checkpoint
from app.features.chat.runs.manual_shell import create_manual_shell_run
from app.features.chat.runs.models import ConversationRun
from app.features.chat.scope import ScopeError
from app.persistence.database import get_session
from app.persistence.models import Conversation


router = APIRouter(tags=["conversation-runs"])


@router.post(
    "/conversations/{conversation_id}/shell",
    response_model=RunAccepted,
    status_code=202,
)
async def create_manual_shell(
    conversation_id: str,
    body: ManualShellCreate,
    session: Session = Depends(get_session),
):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    if conversation.archived_at is not None:
        raise HTTPException(409, "对话已归档，请先恢复")
    if conversation.active_head_run_id:
        head = session.get(ConversationRun, conversation.active_head_run_id)
        if (
            head
            and head.status in TERMINAL_STATUSES
            and not session.scalar(select(RunCheckpoint).where(RunCheckpoint.run_id == head.id))
        ):
            await create_terminal_checkpoint(head.id)
            session.expire_all()
            conversation = session.get(Conversation, conversation_id)
    try:
        run = create_manual_shell_run(session, conversation, body.command)
        session.commit()
    except ScopeError as exc:
        session.rollback()
        raise HTTPException(
            exc.status_code,
            {"code": exc.code, "message": str(exc)},
        ) from exc
    except ValueError as exc:
        session.rollback()
        raise HTTPException(422, str(exc)) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "当前会话已有运行中的任务") from exc
    session.refresh(run)
    return RunAccepted(
        run=run_read(session, run),
        user_message_id=run.user_message_id,
        assistant_message_id=run.assistant_message_id,
    )
