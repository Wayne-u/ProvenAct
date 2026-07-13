from __future__ import annotations

import json

from openai import APIConnectionError, APIStatusError, APITimeoutError, RateLimitError
from sqlalchemy import select

from ...chunking import token_count, truncate_tokens
from ...database import SessionLocal
from ...model_budget import chat_budget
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


def _history_budget(profile: ModelProfile | None, intent: str = "summary") -> int:
    return chat_budget(profile.context_window if profile else None, intent).history_tokens


def _displayable_answer(answer: str, citation_count: int, finish_reason: str) -> str:
    answer = answer.strip()
    if len(answer) < 20:
        raise RuntimeError("模型完成了请求，但没有返回可显示的正文")
    answer = validate_citation_markers(answer, citation_count)
    if finish_reason == "length":
        answer += "\n\n> 回答已达到模型输出上限，以上内容可能不完整。"
    return answer


def _combined_usage(attempts: list[dict]) -> dict:
    latest = attempts[-1]
    return {
        "input_tokens": sum(item.get("input_tokens", 0) for item in attempts),
        "output_tokens": sum(item.get("output_tokens", 0) for item in attempts),
        "total_tokens": sum(item.get("total_tokens", 0) for item in attempts),
        "latency_ms": sum(item.get("latency_ms", 0) for item in attempts),
        "finish_reason": latest.get("finish_reason", ""),
        "attempt_count": len(attempts),
    }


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
        generation_output_limit = 0
        generation_attempts: list[dict] = []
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
            session.refresh(job)
            if job.status == "canceled":
                return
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
                budget = chat_budget(profile.context_window, trace.intent)
                generation_history = _pack_history(
                    previous_messages, budget.history_tokens
                )
                generation_output_limit = max(
                    budget.output_tokens,
                    6000 if conversation.thinking_enabled else 0,
                )
                generation_messages = build_grounded_messages(
                    user_message.content,
                    citations,
                    generation_history,
                )
                client = ModelClient(profile)
                answer, attempt_usage = await client.complete_with_usage(
                    generation_messages,
                    max_tokens=generation_output_limit,
                    thinking_enabled=conversation.thinking_enabled,
                    thinking_effort=conversation.thinking_effort,
                )
                generation_attempts.append(attempt_usage)
                if len(answer.strip()) < 20:
                    repaired_messages = [item.copy() for item in generation_messages]
                    repaired_messages[0]["content"] += (
                        "必须直接返回可显示的最终答案正文，不得只返回思考过程或空内容。"
                    )
                    answer, repair_usage = await client.complete_with_usage(
                        repaired_messages,
                        max_tokens=generation_output_limit,
                        thinking_enabled=False,
                        thinking_effort="off",
                    )
                    repair_usage["repair_reason"] = "empty_or_too_short_content"
                    generation_attempts.append(repair_usage)
                payload["generation_attempts"] = generation_attempts
                job.payload_json = json.dumps(payload, ensure_ascii=False)
                session.commit()
                provider_usage = _combined_usage(generation_attempts)
                answer = _displayable_answer(
                    answer,
                    len(citations),
                    provider_usage.get("finish_reason", ""),
                )
                if provider_usage.get("finish_reason") == "length":
                    provider_usage["truncated"] = True
            if not citations:
                provider_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}

            payload["token_usage"] = {
                "budget_type": budget.budget_type if citations else "no_evidence",
                "evidence_limit": budget.evidence_tokens if citations else 0,
                "history_limit": budget.history_tokens if citations else 0,
                "output_limit": generation_output_limit,
                "evidence_tokens": sum(item.token_count for item in trace.selected_evidence),
                "history_tokens": sum(
                    token_count(item["content"])
                    for item in (generation_history if citations else history)
                ),
                "estimated_output_tokens": token_count(answer),
                "model_calls": trace.model_calls
                + (
                    [
                        {
                            "budget_type": budget.budget_type,
                            "evidence_limit": budget.evidence_tokens,
                            "history_limit": budget.history_tokens,
                            "output_limit": generation_output_limit,
                            "model": profile.model,
                            **item,
                        }
                        for item in generation_attempts
                    ]
                    if citations
                    else []
                ),
                **provider_usage,
            }
            job.payload_json = json.dumps(payload, ensure_ascii=False)
            session.commit()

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
                ) or (isinstance(exc, APIStatusError) and exc.status_code >= 500) or (
                    "没有返回可显示的正文" in str(exc)
                )
            if job:
                job.status = "failed"
                job.error = str(exc)[:1000]
                job.finished_at = utcnow()
                if generation_attempts:
                    payload["generation_attempts"] = generation_attempts
                    job.payload_json = json.dumps(payload, ensure_ascii=False)
            session.commit()
