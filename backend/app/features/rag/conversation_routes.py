import asyncio
import json
import re

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ...database import SessionLocal, get_session
from ...models import Conversation, IngestionJob, KnowledgeBase, Message, ModelProfile, utcnow
from ...schemas import (
    ChatRequest,
    ConversationCreate,
    ConversationRead,
    ConversationUpdate,
    MessageRead,
)
from .folders import descendant_folder_ids


router = APIRouter(tags=["conversations"])


def _default_chat_profile(session: Session) -> ModelProfile:
    return session.scalar(
        select(ModelProfile).where(ModelProfile.kind == "chat", ModelProfile.is_default.is_(True))
    )


@router.post("/conversations", response_model=ConversationRead, status_code=201)
def create_conversation(body: ConversationCreate, session: Session = Depends(get_session)):
    if not session.get(KnowledgeBase, body.knowledge_base_id):
        raise HTTPException(404, "知识库不存在")
    profile = (
        session.get(ModelProfile, body.chat_profile_id)
        if body.chat_profile_id
        else _default_chat_profile(session)
    )
    if not profile or profile.kind != "chat":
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
        if not profile or profile.kind != "chat":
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
    _delete_conversation_jobs(session, conversation_id)
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    conversation.active_retrieval_folder_ids_json = "[]"
    conversation.updated_at = utcnow()
    session.commit()


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str, session: Session = Depends(get_session)):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    _delete_conversation_jobs(session, conversation_id)
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    session.delete(conversation)
    session.commit()


def _delete_conversation_jobs(session: Session, conversation_id: str) -> None:
    for job in session.scalars(
        select(IngestionJob).where(IngestionJob.job_type == "chat")
    ):
        if json.loads(job.payload_json).get("conversation_id") != conversation_id:
            continue
        if job.status == "running":
            job.status = "canceled"
            job.payload_json = json.dumps(
                {"conversation_id": conversation_id, "cleared": True}
            )
            job.finished_at = utcnow()
        else:
            session.delete(job)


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
    return [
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
            failure_stage=item.failure_stage,
            locally_retryable=item.locally_retryable,
            created_at=item.created_at,
        )
        for item in messages
    ]


def _sse(event: str, payload: object) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


def _requests_full_scope(content: str) -> bool:
    value = re.sub(r"\s+", "", content)
    return "@全部资料" in value or any(
        marker in value
        for marker in (
            "从全部资料中",
            "基于全部资料",
            "检索全部资料",
            "在整个知识库中",
            "不要限制文件夹",
        )
    )


def _chat_scope(
    session: Session, conversation: Conversation, body: ChatRequest
) -> tuple[list[str], str]:
    if body.scope_action == "reset" or _requests_full_scope(body.content):
        conversation.active_retrieval_folder_ids_json = "[]"
        return [], "reset"
    if body.scope_action == "set" or body.retrieval_folder_ids:
        try:
            descendant_folder_ids(
                session, conversation.knowledge_base_id, body.retrieval_folder_ids
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        folder_ids = list(dict.fromkeys(body.retrieval_folder_ids))
        conversation.active_retrieval_folder_ids_json = json.dumps(folder_ids)
        return folder_ids, "mention"
    folder_ids = json.loads(conversation.active_retrieval_folder_ids_json or "[]")
    return folder_ids, "inherited" if folder_ids else "default"


def _prepare_chat_job(conversation_id: str, body: ChatRequest) -> tuple[str, str]:
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        if not conversation:
            raise HTTPException(404, "对话不存在")
        active_jobs = session.scalars(
            select(IngestionJob).where(
                IngestionJob.job_type == "chat",
                IngestionJob.status.in_({"queued", "running"}),
            )
        )
        if any(
            json.loads(item.payload_json).get("conversation_id") == conversation_id
            for item in active_jobs
        ):
            raise HTTPException(409, "当前会话已有回答正在后台生成")
        if body.chat_profile_id:
            requested_profile = session.get(ModelProfile, body.chat_profile_id)
            if not requested_profile or requested_profile.kind != "chat":
                raise HTTPException(422, "对话模型配置无效")
            conversation.chat_profile_id = requested_profile.id
        if body.thinking_enabled is not None:
            conversation.thinking_enabled = body.thinking_enabled
        if body.thinking_effort is not None:
            conversation.thinking_effort = body.thinking_effort
        effective_folder_ids, scope_source = _chat_scope(session, conversation, body)
        message_profile = session.get(ModelProfile, conversation.chat_profile_id)
        user_message = Message(
            conversation_id=conversation_id,
            role="user",
            content=body.content,
            status="succeeded",
            retrieval_folder_ids_json=json.dumps(effective_folder_ids),
            scope_source=scope_source,
        )
        assistant = Message(
            conversation_id=conversation_id,
            role="assistant",
            content="",
            model_label=(
                f"{message_profile.name} · {message_profile.model}" if message_profile else ""
            ),
            status="queued",
        )
        session.add_all([user_message, assistant])
        session.flush()
        job = IngestionJob(
            knowledge_base_id=conversation.knowledge_base_id,
            job_type="chat",
            payload_json=json.dumps(
                {
                    "conversation_id": conversation.id,
                    "user_message_id": user_message.id,
                    "assistant_message_id": assistant.id,
                },
                ensure_ascii=False,
            ),
        )
        session.add(job)
        if conversation.title in {"新对话", "知识库问答"}:
            conversation.title = re.sub(r"\s+", " ", body.content).strip()[:32]
        conversation.updated_at = utcnow()
        session.commit()
        return job.id, assistant.id


async def _chat_events(job_id: str, assistant_id: str):
    retrieval_sent = False
    yield _sse("accepted", {"message_id": assistant_id, "job_id": job_id})
    while True:
        with SessionLocal() as session:
            job = session.get(IngestionJob, job_id)
            assistant = session.get(Message, assistant_id)
            if not job or not assistant:
                yield _sse("error", {"message": "后台回答任务已取消"})
                return
            payload = json.loads(job.payload_json)
            retrieval = payload.get("retrieval")
            if retrieval and not retrieval_sent:
                retrieval_sent = True
                yield _sse("retrieval", retrieval)
            if assistant.status == "succeeded":
                yield _sse("token", {"content": assistant.content, "replace": True})
                yield _sse("citations", json.loads(assistant.citations_json))
                yield _sse("done", {"message_id": assistant.id})
                return
            if assistant.status == "failed" or job.status == "failed":
                yield _sse(
                    "error",
                    {
                        "message": assistant.error or job.error or "回答生成失败",
                        "message_id": assistant.id,
                        "locally_retryable": assistant.locally_retryable,
                    },
                )
                return
            if job.status == "canceled":
                yield _sse("error", {"message": "后台回答任务已取消"})
                return
        await asyncio.sleep(0.5)


@router.post("/conversations/{conversation_id}/messages/stream")
def stream_message(conversation_id: str, body: ChatRequest):
    job_id, assistant_id = _prepare_chat_job(conversation_id, body)
    return StreamingResponse(_chat_events(job_id, assistant_id), media_type="text/event-stream")


@router.post("/messages/{message_id}/retry-local", status_code=202)
def retry_message_locally(message_id: str, session: Session = Depends(get_session)):
    failed = session.get(Message, message_id)
    if not failed or failed.role != "assistant" or not failed.locally_retryable:
        raise HTTPException(409, "该回答不能使用本地模型重试")
    conversation = session.get(Conversation, failed.conversation_id)
    kb = session.get(KnowledgeBase, conversation.knowledge_base_id) if conversation else None
    profile = session.get(ModelProfile, kb.local_fallback_profile_id) if kb else None
    if not profile or profile.kind != "chat" or (profile.context_window or 0) > 16000:
        raise HTTPException(409, "知识库尚未配置 12K 本地兜底模型")
    messages = list(
        session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.created_at)
        )
    )
    failed_index = next(index for index, item in enumerate(messages) if item.id == failed.id)
    user_message = next(
        (item for item in reversed(messages[:failed_index]) if item.role == "user"), None
    )
    if not user_message:
        raise HTTPException(409, "找不到对应的用户问题")
    failed_payload: dict = {}
    for candidate in session.scalars(select(IngestionJob).where(IngestionJob.job_type == "chat")):
        payload = json.loads(candidate.payload_json or "{}")
        if payload.get("assistant_message_id") == failed.id:
            failed_payload = payload
            break
    assistant = Message(
        conversation_id=conversation.id,
        role="assistant",
        content="",
        model_label=f"{profile.name} · {profile.model}",
        status="queued",
        retrieval_folder_ids_json=user_message.retrieval_folder_ids_json,
        scope_source=user_message.scope_source,
    )
    session.add(assistant)
    session.flush()
    job = IngestionJob(
        knowledge_base_id=conversation.knowledge_base_id,
        job_type="chat",
        payload_json=json.dumps(
            {
                "conversation_id": conversation.id,
                "user_message_id": user_message.id,
                "assistant_message_id": assistant.id,
                "profile_id_override": profile.id,
                "retry_of": failed.id,
                **(
                    {"retrieval_override": failed_payload["retrieval"]}
                    if failed_payload.get("retrieval")
                    else {"local_replan": True}
                ),
            },
            ensure_ascii=False,
        ),
    )
    session.add(job)
    session.commit()
    return {"message_id": assistant.id, "job_id": job.id}


