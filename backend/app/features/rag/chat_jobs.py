from __future__ import annotations

import json

from sqlalchemy import select

from ...database import SessionLocal
from ...model_client import ModelClient
from ...models import Conversation, IngestionJob, KnowledgeBase, Message, ModelProfile, utcnow
from .chat import (
    build_grounded_messages,
    citations_from_trace,
    citations_json,
    validate_citation_markers,
)
from .retrieval import retrieve


async def process_chat_job(job_id: str) -> None:
    with SessionLocal() as session:
        job = session.get(IngestionJob, job_id)
        if not job or job.status != "queued":
            return
        payload = json.loads(job.payload_json)
        conversation = session.get(Conversation, payload["conversation_id"])
        assistant = session.get(Message, payload["assistant_message_id"])
        user_message = session.get(Message, payload["user_message_id"])
        if not conversation or not assistant or not user_message:
            job.status = "canceled"
            job.finished_at = utcnow()
            session.commit()
            return
        profile = session.get(ModelProfile, conversation.chat_profile_id)
        if not profile or profile.kind != "chat":
            profile = session.scalar(
                select(ModelProfile).where(
                    ModelProfile.kind == "chat", ModelProfile.is_default.is_(True)
                )
            )
        model_label = f"{profile.name} · {profile.model}" if profile else assistant.model_label

        job.status = "running"
        job.started_at = utcnow()
        job.progress = 10
        assistant.status = "running"
        session.commit()

        try:
            messages = list(
                session.scalars(
                    select(Message)
                    .where(Message.conversation_id == conversation.id)
                    .order_by(Message.created_at)
                )
            )
            user_index = next(
                index for index, item in enumerate(messages) if item.id == user_message.id
            )
            history = [
                {"role": item.role, "content": item.content}
                for item in messages[max(0, user_index - 6) : user_index]
                if item.content and item.status == "succeeded"
            ]
            trace = await retrieve(
                session,
                conversation.knowledge_base_id,
                user_message.content,
                history,
                chat_profile_id=conversation.chat_profile_id,
            )
            payload["retrieval"] = trace.model_dump(mode="json")
            job.payload_json = json.dumps(payload, ensure_ascii=False)
            job.progress = 45
            session.commit()

            knowledge_base = session.get(KnowledgeBase, conversation.knowledge_base_id)
            if (
                not trace.hits
                or (trace.hits[0].rerank_score or 0) < knowledge_base.evidence_threshold
            ):
                answer = "知识库中没有找到足够可靠的依据，暂时无法回答这个问题。"
                citations = []
            else:
                citations = citations_from_trace(trace)
                if not profile:
                    raise RuntimeError("尚未配置对话模型")
                max_tokens = 12000 if conversation.thinking_enabled else 3600
                answer = await ModelClient(profile).complete(
                    build_grounded_messages(user_message.content, citations),
                    max_tokens=max_tokens,
                    thinking_enabled=conversation.thinking_enabled,
                    thinking_effort=conversation.thinking_effort,
                )
                answer = validate_citation_markers(answer.strip(), len(citations))
                if len(answer) < 20:
                    raise RuntimeError("模型完成了请求，但没有返回可显示的正文")

            session.expire_all()
            job = session.get(IngestionJob, job_id)
            assistant = session.get(Message, payload["assistant_message_id"])
            conversation = session.get(Conversation, payload["conversation_id"])
            if not job or job.status == "canceled" or not assistant or not conversation:
                return
            assistant.content = answer
            assistant.citations_json = citations_json(citations)
            assistant.model_label = model_label
            assistant.status = "succeeded"
            assistant.error = None
            conversation.updated_at = utcnow()
            job.status = "succeeded"
            job.progress = 100
            job.finished_at = utcnow()
            session.commit()
        except Exception as exc:
            assistant = session.get(Message, payload["assistant_message_id"])
            job = session.get(IngestionJob, job_id)
            if assistant:
                assistant.status = "failed"
                assistant.error = str(exc)[:1000]
            if job:
                job.status = "failed"
                job.error = str(exc)[:1000]
                job.finished_at = utcnow()
            session.commit()
