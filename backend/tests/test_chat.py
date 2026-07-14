import json
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.features.chat.models import ConversationRun, RunEvent
from app.features.chat.service import (
    _used_citations,
    process_chat_run,
    requires_initial_knowledge_tool,
)
from app.features.tools.base import DisplayField, InvokedTool, ToolResult
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, KnowledgeBase, Message, ModelProfile
from app.runtime.tool_loop import run_tool_loop


def test_only_citations_used_in_answer_are_persisted():
    answer, citations = _used_citations(
        "结论一 [E2]。重复引用 [E2]，不存在的引用 [E9]。",
        [
            {"evidence_id": "E1", "document_id": "doc-1", "chunk_id": "chunk-1"},
            {"evidence_id": "E2", "document_id": "doc-2", "chunk_id": "chunk-2"},
        ],
    )

    assert answer == "结论一 [1]。重复引用 [1]，不存在的引用 。"
    assert [item["document_id"] for item in citations] == ["doc-2"]
    assert citations[0]["index"] == 1


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("你好", False),
        ("把上面的回答再简化一下", False),
        ("请改写这句话：TPSN 很重要", False),
        ("TPSN 是什么？", True),
        ("比较 TPSN 和 RBS 的同步精度", True),
        ("tpsn", True),
    ],
)
def test_knowledge_questions_require_an_initial_tool(content, expected):
    assert requires_initial_knowledge_tool(content) is expected


@pytest.mark.asyncio
async def test_tool_limit_forces_final_answer_with_existing_evidence():
    class Registry:
        @staticmethod
        def definitions(**_kwargs):
            return [{"type": "function", "function": {"name": "search"}}]

        @staticmethod
        def get(_name):
            return type("Spec", (), {"counts_toward_budget": True})()

        has_budget_exempt_tools = False

    class Invoker:
        registry = Registry()

        @staticmethod
        async def invoke_many(_session_factory, _context, _calls):
            citation = {
                "document_id": "doc-1",
                "document_name": "资料.pdf",
                "chunk_id": "chunk-1",
                "page": 3,
            }
            return [
                InvokedTool(
                    "search",
                    "搜索知识库",
                    [DisplayField("检索词", "测试")],
                    ToolResult({"results": [citation]}, "找到 1 条证据", citations=[citation]),
                )
            ]

    class Client:
        final_messages = []
        final_kwargs = {}

        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            return (
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "function": {
                                "name": "search",
                                "arguments": json.dumps({"query": "测试"}),
                            },
                        }
                    ],
                },
                {"input_tokens": 10, "output_tokens": 5},
            )

        async def complete_with_usage(self, messages, **_kwargs):
            self.final_messages = messages
            self.final_kwargs = _kwargs
            if any(message.get("role") == "tool" or message.get("tool_calls") for message in messages):
                return "<｜｜DSML｜｜tool_calls>不应成为最终答案</｜｜DSML｜｜tool_calls>", {}
            return "基于已有证据作答 [E1]。", {"input_tokens": 8, "output_tokens": 4}

    activities = []

    async def observe(activity):
        activities.append(activity.phase)

    client = Client()
    result = await run_tool_loop(
        client,
        [{"role": "user", "content": "测试"}],
        Invoker(),
        object(),
        max_rounds=4,
        max_tool_calls=1,
        max_output_tokens=1000,
        max_tool_result_tokens=1000,
        thinking_effort="off",
        observer=observe,
    )

    assert result.tool_calls_used == 1
    assert result.content == "基于已有证据作答 [E1]。"
    assert activities == ["started", "finished"]
    assert "E1" in client.final_messages[-1]["content"]
    assert {message["role"] for message in client.final_messages} == {"system", "user"}
    assert all("tool_calls" not in message for message in client.final_messages)
    assert client.final_kwargs["thinking_enabled"] is False
    assert client.final_kwargs["thinking_effort"] == "off"


@pytest.mark.asyncio
async def test_chat_run_can_answer_without_tools(monkeypatch):
    init_database()

    class DirectClient:
        def __init__(self, _profile):
            pass

        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            return {"content": "你好！", "tool_calls": []}, {
                "input_tokens": 12,
                "output_tokens": 3,
                "reasoning_tokens": 0,
            }

    monkeypatch.setattr("app.features.chat.service.ModelClient", DirectClient)
    with SessionLocal() as session:
        embedding = session.scalar(select(ModelProfile).where(ModelProfile.kind == "embedding"))
        profile = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
        kb = KnowledgeBase(name=f"智能聊天测试-{uuid4()}", embedding_profile_id=embedding.id)
        session.add(kb)
        session.flush()
        conversation = Conversation(
            knowledge_base_id=kb.id,
            chat_profile_id=profile.id,
        )
        session.add(conversation)
        session.flush()
        user = Message(conversation_id=conversation.id, role="user", content="你好")
        assistant = Message(
            conversation_id=conversation.id,
            role="assistant",
            content="",
            status="queued",
        )
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            model_profile_id=profile.id,
            max_tool_calls=8,
        )
        session.add(run)
        session.commit()
        ids = run.id, assistant.id, conversation.id, kb.id

    await process_chat_run(ids[0])

    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        assistant = session.get(Message, ids[1])
        assert run.status == "succeeded"
        assert run.tool_calls_used == 0
        assert assistant.content == "你好！"
        assert session.scalar(
            select(RunEvent).where(RunEvent.run_id == run.id, RunEvent.event_type == "done")
        )
        session.execute(delete(RunEvent).where(RunEvent.run_id == run.id))
        session.delete(run)
        session.execute(delete(Message).where(Message.conversation_id == ids[2]))
        session.execute(delete(Conversation).where(Conversation.id == ids[2]))
        session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == ids[3]))
        session.commit()
