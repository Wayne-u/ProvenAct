from __future__ import annotations

import json

from openai import APIConnectionError, APIStatusError, APITimeoutError, RateLimitError
from sqlalchemy import select

from ...chunking import token_count, truncate_tokens
from ...database import SessionLocal
from ...model_client import ModelClient
from ...models import Conversation, IngestionJob, KnowledgeBase, Message, ModelProfile, utcnow
from ...schemas import RetrievalTrace
from .chat import (
    build_grounded_messages,
    citations_from_trace,
    citations_json,
    validate_citation_markers,
)
from .retrieval import retrieve, trim_trace_evidence


def _pack_history(messages: list[Message], limit: int) -> list[dict[str, str]]:
    selected: list[dict[str, str]] = []
    remaining = limit
    for message in reversed(messages):
        if not message.content or message.status != "succeeded" or remaining <= 0:
            continue
        content = truncate_tokens(message.content, remaining)
        size = token_count(content)
        selected.append({"role": message.role, "content": content})
        remaining -= size
    selected.reverse()
    return selected


def _history_budget(profile: ModelProfile | None, intent: str | None = None) -> int:
    if not profile or (profile.context_window or 12000) <= 16000:
        return 800
    return 6000 if intent in {"comparison", "exploratory"} else 4000 if intent else 6000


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
        profile = session.get(
            ModelProfile, payload.get("profile_id_override") or conversation.chat_profile_id
        )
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

        stage = "retrieval"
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
            previous_messages = messages[:user_index]
            history = _pack_history(previous_messages, _history_budget(profile))
            if payload.get("retrieval_override"):
                trace = RetrievalTrace.model_validate(payload["retrieval_override"])
                if profile and (profile.context_window or 12000) <= 16000:
                    trace = trim_trace_evidence(trace, 5500)
            else:
                trace = await retrieve(
                    session,
                    conversation.knowledge_base_id,
                    user_message.content,
                    history,
                    chat_profile_id=profile.id if profile else conversation.chat_profile_id,
                    planner_profile_id=profile.id if payload.get("local_replan") else None,
                    retrieval_folder_ids=json.loads(user_message.retrieval_folder_ids_json or "[]"),
                )
            payload["retrieval"] = trace.model_dump(mode="json")
            job.payload_json = json.dumps(payload, ensure_ascii=False)
            job.progress = 45
            session.commit()

            knowledge_base = session.get(KnowledgeBase, conversation.knowledge_base_id)
            if (
                not trace.selected_evidence
                or (trace.selected_evidence[0].rerank_score or 0)
                < knowledge_base.evidence_threshold
            ):
                answer = "知识库中没有找到足够可靠的依据，暂时无法回答这个问题。"
                citations = []
            else:
                citations = citations_from_trace(trace)
                if not profile:
                    raise RuntimeError("尚未配置对话模型")
                stage = "generation"
                local = (profile.context_window or 12000) <= 16000
                max_tokens = (
                    2000
                    if local
                    else {
                        "fact": 2500,
                        "summary": 4000,
                        "procedural": 4000,
                        "code": 4000,
                        "comparison": 6000,
                        "exploratory": 6000,
                    }.get(trace.intent, 4000)
                )
                generation_history = _pack_history(
                    previous_messages, _history_budget(profile, trace.intent)
                )
                answer, provider_usage = await ModelClient(profile).complete_with_usage(
                    build_grounded_messages(
                        trace.standalone_question,
                        citations,
                        generation_history,
                    ),
                    max_tokens=max_tokens,
                    thinking_enabled=conversation.thinking_enabled,
                    thinking_effort=conversation.thinking_effort,
                )
                answer = validate_citation_markers(answer.strip(), len(citations))
                if len(answer) < 20:
                    raise RuntimeError("模型完成了请求，但没有返回可显示的正文")
            if not citations:
                provider_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}

            payload["token_usage"] = {
                "budget_type": "local_12k"
                if (profile and (profile.context_window or 0) <= 16000)
                else trace.intent,
                "evidence_tokens": sum(item.token_count for item in trace.selected_evidence),
                "history_tokens": sum(token_count(item["content"]) for item in history),
                "estimated_output_tokens": token_count(answer),
                **provider_usage,
            }
            job.payload_json = json.dumps(payload, ensure_ascii=False)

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
                assistant.failure_stage = stage
                assistant.locally_retryable = isinstance(
                    exc, (APIConnectionError, APITimeoutError, RateLimitError)
                ) or (isinstance(exc, APIStatusError) and exc.status_code >= 500)
            if job:
                job.status = "failed"
                job.error = str(exc)[:1000]
                job.finished_at = utcnow()
            session.commit()
