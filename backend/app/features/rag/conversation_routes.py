import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ...persistence.database import get_session
from ...persistence.models import Conversation, KnowledgeBase, Message, ModelProfile, utcnow
from ..chat.models import ConversationRun
from ..chat.schemas import (
    ConversationCreate,
    ConversationRead,
    ConversationUpdate,
    MessageRead,
)
from ..chat.service import delete_conversation_runs

router = APIRouter(tags=["conversations"])
ACTIVE_RUN_STATUSES = {"queued", "running", "canceling"}


def _default_chat_profile(session: Session) -> ModelProfile:
    return session.scalar(
        select(ModelProfile).where(
            ModelProfile.kind == "chat",
            ModelProfile.is_enabled.is_(True),
            ModelProfile.is_default.is_(True),
        )
    )


def _ensure_no_active_run(session: Session, conversation_id: str) -> None:
    active = session.scalar(
        select(ConversationRun.id).where(
            ConversationRun.conversation_id == conversation_id,
            ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
        )
    )
    if active:
        raise HTTPException(409, "请先取消当前会话中的运行")


@router.post("/conversations", response_model=ConversationRead, status_code=201)
def create_conversation(body: ConversationCreate, session: Session = Depends(get_session)):
    if not session.get(KnowledgeBase, body.knowledge_base_id):
        raise HTTPException(404, "知识库不存在")
    profile = (
        session.get(ModelProfile, body.chat_profile_id)
        if body.chat_profile_id
        else _default_chat_profile(session)
    )
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise HTTPException(422, "对话模型配置无效")
    conversation = Conversation(**body.model_dump(exclude={"chat_profile_id"}))
    conversation.chat_profile_id = profile.id
    session.add(conversation)
    session.commit()
    return conversation


@router.get("/conversations", response_model=list[ConversationRead])
def list_conversations(
    knowledge_base_id: str | None = None, session: Session = Depends(get_session)
):
    query = select(Conversation)
    if knowledge_base_id:
        query = query.where(Conversation.knowledge_base_id == knowledge_base_id)
    return list(session.scalars(query.order_by(Conversation.updated_at.desc())))


@router.patch("/conversations/{conversation_id}", response_model=ConversationRead)
def update_conversation(
    conversation_id: str,
    body: ConversationUpdate,
    session: Session = Depends(get_session),
):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    changes = body.model_dump(exclude_unset=True)
    if "chat_profile_id" in changes:
        profile = session.get(ModelProfile, changes["chat_profile_id"])
        if not profile or profile.kind != "chat" or not profile.is_enabled:
            raise HTTPException(422, "对话模型配置无效")
    for key, value in changes.items():
        setattr(conversation, key, value)
    conversation.updated_at = utcnow()
    session.commit()
    return conversation


@router.post(
    "/conversations/{conversation_id}/retrieval-scope/reset", response_model=ConversationRead
)
def reset_conversation_retrieval_scope(
    conversation_id: str, session: Session = Depends(get_session)
):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    conversation.active_retrieval_folder_ids_json = "[]"
    conversation.updated_at = utcnow()
    session.commit()
    return conversation


@router.delete("/conversations/{conversation_id}/messages", status_code=204)
def clear_conversation(conversation_id: str, session: Session = Depends(get_session)):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    _ensure_no_active_run(session, conversation_id)
    delete_conversation_runs(session, [conversation_id])
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    conversation.active_retrieval_folder_ids_json = "[]"
    conversation.updated_at = utcnow()
    session.commit()


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str, session: Session = Depends(get_session)):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    _ensure_no_active_run(session, conversation_id)
    delete_conversation_runs(session, [conversation_id])
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    session.delete(conversation)
    session.commit()


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageRead])
def list_messages(conversation_id: str, session: Session = Depends(get_session)):
    if not session.get(Conversation, conversation_id):
        raise HTTPException(404, "对话不存在")
    messages = list(
        session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at)
        )
    )
    assistant_ids = [item.id for item in messages if item.role == "assistant"]
    runs_by_message = {
        run.assistant_message_id: run
        for run in session.scalars(
            select(ConversationRun).where(
                ConversationRun.assistant_message_id.in_(assistant_ids)
            )
        )
    } if assistant_ids else {}
    response = []
    for item in messages:
        run = runs_by_message.get(item.id)
        response.append(
            MessageRead(
                id=item.id,
                role=item.role,
                content=item.content,
                citations=json.loads(item.citations_json),
                model_label=item.model_label,
                status=item.status,
                error=item.error,
                retrieval_folder_ids=json.loads(item.retrieval_folder_ids_json or "[]"),
                scope_source=item.scope_source,
                report_summary=item.report_summary,
                run_id=run.id if run else None,
                run_mode=run.mode if run else None,
                run_status=run.status if run else None,
                created_at=item.created_at,
            )
        )
    return response
