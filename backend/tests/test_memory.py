import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.features.chat.context_budget import prepare_chat_context
from app.features.chat.memory import (
    MemoryMaintenanceError,
    complete_turns,
    maintain_conversation_memory,
    memory_token_limit,
    merge_research_outcome,
)
from app.features.chat.memory_schema import ConversationMemoryV2, validate_memory
from app.features.chat.models import ConversationRun
from app.features.chat.scope import RunScopeSnapshot
from app.features.projects.models import Project
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import (
    EMPTY_CONVERSATION_MEMORY,
    Conversation,
    KnowledgeBase,
    Message,
    ModelProfile,
)
from app.runtime.workspace.paths import Workspace


def _project(session) -> Project:
    workspace = Workspace.open(str(Path.cwd()))
    root_key = str(workspace.root).casefold()
    project = session.scalar(select(Project).where(Project.root_key == root_key))
    if not project:
        project = Project(
            name="memory-tests",
            root_path=str(workspace.root),
            root_key=root_key,
        )
        session.add(project)
        session.flush()
    project.archived_at = None
    return project


def _conversation_with_turns(turn_count: int):
    init_database()
    with SessionLocal() as session:
        profile = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
        assert profile
        kb = KnowledgeBase(name=f"memory-kb-{uuid4()}")
        session.add(kb)
        session.flush()
        project = _project(session)
        conversation = Conversation(
            project_id=project.id,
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
            session.add(
                ConversationRun(
                    conversation_id=conversation.id,
                    user_message_id=user.id,
                    assistant_message_id=assistant.id,
                    status="succeeded",
                    stage="done",
                    model_profile_id=profile.id,
                    scope_json=RunScopeSnapshot().model_dump_json(),
                    workspace_root=project.root_path,
                )
            )
        session.commit()
        session.expunge(profile)
        return conversation.id, kb.id, profile, user_ids, assistant_ids


def _delete_conversation(conversation_id: str, kb_id: str) -> None:
    with SessionLocal() as session:
        session.execute(
            delete(ConversationRun).where(
                ConversationRun.conversation_id == conversation_id
            )
        )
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
    conversation_id, kb_id, profile, user_ids, assistant_ids = _conversation_with_turns(10)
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
        result = await maintain_conversation_memory(conversation_id, profile)

        assert result.status == "compacted"
        assert result.usage["input_tokens"] == 120
        assert len(calls) == 1
        request = json.loads(calls[0][0][1]["content"])
        assert len(request["new_dialogue"]) == 20
        assert request["allowed_user_source_message_ids"] == user_ids
        assert request["allowed_assistant_source_message_ids"] == assistant_ids
        assert calls[0][1]["thinking_enabled"] is False
        assert calls[0][1]["thinking_effort"] == "off"
        assert calls[0][1]["response_format"] == {"type": "json_object"}
        with SessionLocal() as session:
            conversation = session.get(Conversation, conversation_id)
            assert conversation.memory_until_message_id == assistant_ids[3]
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
                knowledge_scopes=(),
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
        assert dialogue[0]["content"] == "用户问题 5"
        assert dialogue[-1]["content"] == "助手回答 10"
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
    conversation_id, kb_id, profile, _user_ids, _assistant_ids = _conversation_with_turns(10)

    class InvalidMemoryClient:
        def __init__(self, _profile):
            pass

        @staticmethod
        async def complete_with_usage(_messages, **_kwargs):
            return invalid_content, {"input_tokens": 10, "output_tokens": 2}

    monkeypatch.setattr("app.features.chat.memory.ModelClient", InvalidMemoryClient)
    try:
        with pytest.raises(MemoryMaintenanceError, match="数据无效") as error:
            await maintain_conversation_memory(conversation_id, profile)

        assert error.value.usage == {"input_tokens": 10, "output_tokens": 2}
        with SessionLocal() as session:
            conversation = session.get(Conversation, conversation_id)
            assert conversation.memory_until_message_id is None
            assert conversation.memory_json == EMPTY_CONVERSATION_MEMORY
    finally:
        _delete_conversation(conversation_id, kb_id)


@pytest.mark.asyncio
async def test_manual_memory_refresh_does_not_advance_two_recent_turns(monkeypatch):
    conversation_id, kb_id, profile, user_ids, _assistant_ids = _conversation_with_turns(2)

    class MemoryClient:
        def __init__(self, _profile):
            pass

        @staticmethod
        async def complete_with_usage(_messages, **_kwargs):
            return json.dumps(
                {
                    "version": 2,
                    "goals": [
                        {"text": "立即修正目标", "source_message_id": user_ids[-1]}
                    ],
                    "preferences": [],
                    "constraints": [],
                    "decisions": [],
                    "facts": [],
                    "entities": [],
                    "open_items": [],
                    "outcomes": [],
                },
                ensure_ascii=False,
            ), {"input_tokens": 12, "output_tokens": 3}

    monkeypatch.setattr("app.features.chat.memory.ModelClient", MemoryClient)
    try:
        result = await maintain_conversation_memory(
            conversation_id,
            profile,
            force=True,
        )

        assert result.status == "refreshed"
        assert result.boundary_message_id is None
        with SessionLocal() as session:
            conversation = session.get(Conversation, conversation_id)
            assert conversation.memory_until_message_id is None
    finally:
        _delete_conversation(conversation_id, kb_id)


@pytest.mark.asyncio
async def test_history_pressure_compacts_to_two_turns_with_unchanged_memory(monkeypatch):
    conversation_id, kb_id, profile, _user_ids, assistant_ids = _conversation_with_turns(5)
    with SessionLocal() as session:
        messages = session.scalars(
            select(Message).where(Message.conversation_id == conversation_id)
        ).all()
        for message in messages:
            message.content = "高密度上下文" * 1_500
        session.commit()

    class MemoryClient:
        def __init__(self, _profile):
            pass

        @staticmethod
        async def complete_with_usage(_messages, **_kwargs):
            return EMPTY_CONVERSATION_MEMORY, {"input_tokens": 30_000, "output_tokens": 20}

    monkeypatch.setattr("app.features.chat.memory.ModelClient", MemoryClient)
    try:
        result = await maintain_conversation_memory(conversation_id, profile)

        assert result.status == "compacted"
        assert result.boundary_message_id == assistant_ids[2]
        with SessionLocal() as session:
            conversation = session.get(Conversation, conversation_id)
            assert conversation.memory_json == EMPTY_CONVERSATION_MEMORY
            assert conversation.memory_until_message_id == assistant_ids[2]
    finally:
        _delete_conversation(conversation_id, kb_id)


@pytest.mark.asyncio
async def test_deep_research_adds_one_outcome_from_report_summary(monkeypatch):
    conversation_id, kb_id, profile, user_ids, assistant_ids = _conversation_with_turns(1)
    with SessionLocal() as session:
        assistant = session.get(Message, assistant_ids[0])
        assistant.content = "不应进入记忆模型的完整长报告"
        assistant.report_summary = "研究确认了轻量上下文方案的关键取舍"
        session.commit()
    calls = []

    class MemoryClient:
        def __init__(self, _profile):
            pass

        @staticmethod
        async def complete_with_usage(messages, **_kwargs):
            calls.append(messages)
            return json.dumps(
                {
                    "version": 2,
                    "goals": [],
                    "preferences": [],
                    "constraints": [],
                    "decisions": [],
                    "facts": [],
                    "entities": [],
                    "open_items": [],
                    "outcomes": [
                        {
                            "text": "轻量上下文方案的关键取舍已确认",
                            "source_message_id": assistant_ids[0],
                        }
                    ],
                },
                ensure_ascii=False,
            ), {"input_tokens": 20, "output_tokens": 5}

    monkeypatch.setattr("app.features.chat.memory.ModelClient", MemoryClient)
    try:
        result = await merge_research_outcome(
            conversation_id,
            profile,
            user_ids[0],
            assistant_ids[0],
        )

        assert result.status == "refreshed"
        request = json.loads(calls[0][1]["content"])
        assert request["new_dialogue"][1]["content"] == "研究确认了轻量上下文方案的关键取舍"
        assert "完整长报告" not in calls[0][1]["content"]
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


def test_memory_discards_items_assigned_to_the_wrong_source_role():
    memory = ConversationMemoryV2.model_validate(
        {
            "version": 2,
            "goals": [],
            "preferences": [],
            "constraints": [],
            "decisions": [],
            "facts": [{"text": "助手推断", "source_message_id": "assistant"}],
            "entities": [],
            "open_items": [],
            "outcomes": [{"text": "用户自述", "source_message_id": "user"}],
        }
    )

    validated = validate_memory(
        memory,
        source_roles={"user": "user", "assistant": "assistant"},
        token_limit=4_096,
    )

    assert validated.facts == []
    assert validated.outcomes == []
