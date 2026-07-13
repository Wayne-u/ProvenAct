import json
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.database import SessionLocal, init_database
from app.features.rag import chat_jobs
from app.features.rag.chat import build_grounded_messages, validate_citation_markers
from app.models import Conversation, IngestionJob, KnowledgeBase, Message, ModelProfile
from app.schemas import RetrievalTrace


def test_invalid_citation_markers_are_removed():
    answer = validate_citation_markers("事实一 [1]，未知来源 [9]。", 2)
    assert "[1]" in answer
    assert "[9]" not in answer


def test_grounded_messages_keep_session_history_before_current_question():
    history = [
        {"role": "user", "content": "第一轮问题"},
        {"role": "assistant", "content": "第一轮回答"},
    ]

    messages = build_grounded_messages("继续比较", [], history)

    assert messages[1:3] == history
    assert messages[-1]["content"].startswith("问题：继续比较")


def test_length_limited_answer_keeps_generated_content():
    answer = chat_jobs._displayable_answer("已有的完整可读正文 [1]，但尚未生成结束。", 1, "length")

    assert answer.startswith("已有的完整可读正文 [1]")
    assert "可能不完整" in answer


def test_generation_attempt_usage_is_aggregated():
    usage = chat_jobs._combined_usage(
        [
            {
                "input_tokens": 100,
                "output_tokens": 50,
                "total_tokens": 150,
                "latency_ms": 2000,
                "finish_reason": "stop",
            },
            {
                "input_tokens": 100,
                "output_tokens": 30,
                "total_tokens": 130,
                "latency_ms": 1000,
                "finish_reason": "stop",
            },
        ]
    )

    assert usage == {
        "input_tokens": 200,
        "output_tokens": 80,
        "total_tokens": 280,
        "latency_ms": 3000,
        "finish_reason": "stop",
        "attempt_count": 2,
    }


@pytest.mark.asyncio
async def test_chat_job_finishes_without_stream_client(monkeypatch):
    init_database()

    async def no_hits(*_args, **_kwargs):
        return RetrievalTrace(
            original_query="后台问题",
            standalone_question="后台问题",
            route="single",
            intent="fact",
            subqueries=["后台问题"],
            candidates=[],
            selected_evidence=[],
            elapsed_ms=5,
        )

    monkeypatch.setattr(chat_jobs, "retrieve", no_hits)
    with SessionLocal() as session:
        embedding = session.scalar(select(ModelProfile).where(ModelProfile.kind == "embedding"))
        chat = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
        kb = KnowledgeBase(name=f"后台问答测试库-{uuid4()}", embedding_profile_id=embedding.id)
        session.add(kb)
        session.flush()
        conversation = Conversation(
            knowledge_base_id=kb.id,
            title="后台测试",
            chat_profile_id=chat.id,
        )
        session.add(conversation)
        session.flush()
        user = Message(conversation_id=conversation.id, role="user", content="后台问题")
        assistant = Message(
            conversation_id=conversation.id,
            role="assistant",
            content="",
            status="queued",
        )
        session.add_all([user, assistant])
        session.flush()
        job = IngestionJob(
            knowledge_base_id=kb.id,
            job_type="chat",
            payload_json=json.dumps(
                {
                    "conversation_id": conversation.id,
                    "user_message_id": user.id,
                    "assistant_message_id": assistant.id,
                }
            ),
        )
        session.add(job)
        session.commit()
        ids = job.id, assistant.id, conversation.id, kb.id

    await chat_jobs.process_chat_job(ids[0])

    with SessionLocal() as session:
        assistant = session.get(Message, ids[1])
        assert assistant.status == "succeeded"
        assert assistant.content
        assert assistant.model_label == f"{chat.name} · {chat.model}"
        assert session.get(IngestionJob, ids[0]).status == "succeeded"
        session.execute(delete(IngestionJob).where(IngestionJob.id == ids[0]))
        session.execute(delete(Message).where(Message.conversation_id == ids[2]))
        session.execute(delete(Conversation).where(Conversation.id == ids[2]))
        session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == ids[3]))
        session.commit()
