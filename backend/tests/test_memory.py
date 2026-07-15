import json
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.features.chat.context_budget import prepare_chat_context
from app.features.chat.memory import complete_turns, memory_token_limit, update_conversation_memory
from app.features.chat.memory_schema import ConversationMemoryV2, validate_memory
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import (
    EMPTY_CONVERSATION_MEMORY,
    Conversation,
    KnowledgeBase,
    Message,
    ModelProfile,
)


def _conversation_with_turns(turn_count: int):
    init_database()
    with SessionLocal() as session:
        profile = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
        assert profile
        kb = KnowledgeBase(name=f"memory-kb-{uuid4()}")
        session.add(kb)
        session.flush()
        conversation = Conversation(
            knowledge_base_id=kb.id,
            chat_profile_id=profile.id,
        )
        session.add(conversation)
        session.flush()
        user_ids = []
        assistant_ids = []
        for index in range(turn_count):
            user = Message(
                conversation_id=conversation.id,
                role="user",
                content=f"用户问题 {index + 1}",
                status="succeeded",
            )
            session.add(user)
            session.flush()
            user_ids.append(user.id)
            assistant = Message(
                conversation_id=conversation.id,
                role="assistant",
                content=f"助手回答 {index + 1}",
                status="succeeded",
            )
            session.add(assistant)
            session.flush()
            assistant_ids.append(assistant.id)
        session.commit()
        session.expunge(profile)
        return conversation.id, kb.id, profile, user_ids, assistant_ids


def _delete_conversation(conversation_id: str, kb_id: str) -> None:
    with SessionLocal() as session:
        session.execute(delete(Message).where(Message.conversation_id == conversation_id))
        conversation = session.get(Conversation, conversation_id)
        if conversation:
            session.delete(conversation)
        kb = session.get(KnowledgeBase, kb_id)
        if kb:
            session.delete(kb)
        session.commit()


@pytest.mark.asyncio
async def test_memory_update_keeps_six_recent_complete_turns(monkeypatch):
    conversation_id, kb_id, profile, user_ids, assistant_ids = _conversation_with_turns(8)
    calls = []

    class MemoryClient:
        def __init__(self, _profile):
            pass

        @staticmethod
        async def complete_with_usage(messages, **kwargs):
            calls.append((messages, kwargs))
            return json.dumps(
                {
                        "version": 2,
                        "goals": [
                            {"text": "完成部署", "source_message_id": user_ids[0]}
                        ],
                        "preferences": [
                            {"text": "使用中文", "source_message_id": user_ids[1]}
                        ],
                        "constraints": [
                            {"text": "保持兼容", "source_message_id": user_ids[0]}
                        ],
                        "decisions": [],
                        "facts": [],
                        "entities": [
                            {"text": "服务 A", "source_message_id": user_ids[0]}
                        ],
                        "open_items": [
                            {"text": "确认端口", "source_message_id": user_ids[1]}
                        ],
                        "outcomes": [],
                },
                ensure_ascii=False,
            ), {"input_tokens": 120, "output_tokens": 40, "reasoning_tokens": 0}

    monkeypatch.setattr("app.features.chat.memory.ModelClient", MemoryClient)
    try:
        usage = await update_conversation_memory(conversation_id, profile)

        assert usage["input_tokens"] == 120
        assert len(calls) == 1
        assert calls[0][1]["thinking_enabled"] is False
        assert calls[0][1]["thinking_effort"] == "off"
        assert calls[0][1]["response_format"] == {"type": "json_object"}
        with SessionLocal() as session:
            conversation = session.get(Conversation, conversation_id)
            assert conversation.memory_until_message_id == assistant_ids[1]
            assert json.loads(conversation.memory_json)["goals"][0]["text"] == "完成部署"
            current = Message(
                conversation_id=conversation_id,
                role="user",
                content="当前问题",
                status="succeeded",
            )
            session.add(current)
            session.commit()
            current_id = current.id

        with SessionLocal() as session:
            conversation = session.get(Conversation, conversation_id)
            knowledge_base = session.get(KnowledgeBase, kb_id)
            assert conversation and knowledge_base
            prepared = prepare_chat_context(
                session,
                knowledge_base=knowledge_base,
                conversation=conversation,
                profile=profile,
                current_content="当前问题",
                current_message_id=current_id,
                thinking_effort="off",
                folder_ids=[],
            )
        dialogue = [
            message
            for message in prepared.messages
            if message["role"] in {"user", "assistant"}
        ][:-1]
        assert len(dialogue) == 12
        assert dialogue[0]["content"] == "用户问题 3"
        assert dialogue[-1]["content"] == "助手回答 8"
        assert any(
            '"preferences"' in message["content"] and "使用中文" in message["content"]
            for message in prepared.messages
            if message["role"] == "system"
        )
    finally:
        _delete_conversation(conversation_id, kb_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_content", ["不是 JSON", '{"version": 1}'])
async def test_invalid_memory_json_does_not_advance_boundary(
    monkeypatch, invalid_content
):
    conversation_id, kb_id, profile, _user_ids, _assistant_ids = _conversation_with_turns(7)

    class InvalidMemoryClient:
        def __init__(self, _profile):
            pass

        @staticmethod
        async def complete_with_usage(_messages, **_kwargs):
            return invalid_content, {"input_tokens": 10, "output_tokens": 2}

    monkeypatch.setattr("app.features.chat.memory.ModelClient", InvalidMemoryClient)
    try:
        usage = await update_conversation_memory(conversation_id, profile)

        assert usage == {"input_tokens": 10, "output_tokens": 2}
        with SessionLocal() as session:
            conversation = session.get(Conversation, conversation_id)
            assert conversation.memory_until_message_id is None
            assert conversation.memory_json == EMPTY_CONVERSATION_MEMORY
    finally:
        _delete_conversation(conversation_id, kb_id)


def test_failed_canceled_and_empty_messages_do_not_enter_memory():
    messages = [
        Message(role="user", content="失败问题", status="succeeded"),
        Message(role="assistant", content="失败回答", status="failed"),
        Message(role="user", content="取消问题", status="succeeded"),
        Message(role="assistant", content="", status="canceled"),
        Message(role="user", content="有效问题", status="succeeded"),
        Message(role="assistant", content="有效回答", status="succeeded"),
    ]

    turns = complete_turns(messages)

    assert [[message.content for message in turn] for turn in turns] == [
        ["有效问题", "有效回答"]
    ]


def test_memory_budget_scales_from_64k_and_caps_at_8k():
    profile_64k = ModelProfile(context_window=64_000, max_output_tokens=16_000)
    profile_128k = ModelProfile(context_window=128_000, max_output_tokens=16_000)

    assert 4_096 <= memory_token_limit(profile_64k) < 5_000
    assert memory_token_limit(profile_128k) == 8_192


def test_memory_rejects_items_with_unknown_sources():
    memory = ConversationMemoryV2.model_validate(
        {
            "version": 2,
            "goals": [{"text": "新增目标", "source_message_id": "missing"}],
            "preferences": [],
            "constraints": [],
            "decisions": [],
            "facts": [],
            "entities": [],
            "open_items": [],
            "outcomes": [],
        }
    )

    with pytest.raises(ValueError, match="当前会话之外"):
        validate_memory(
            memory,
            source_roles={},
            token_limit=4_096,
        )
