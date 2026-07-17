import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.features.chat.context_budget import prepare_chat_context
from app.features.chat.memory import maintain_conversation_memory, merge_research_outcome
from app.features.chat.memory_schema import ConversationMemoryV2
from app.features.chat.models import ConversationRun
from app.features.chat.scope import RunScopeSnapshot
from app.features.projects.models import Project
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, KnowledgeBase, Message, ModelProfile
from app.runtime.workspace.paths import Workspace


def _project(session) -> Project:
    workspace = Workspace.open(str(Path.cwd()))
    root_key = str(workspace.root).casefold()
    project = session.scalar(select(Project).where(Project.root_key == root_key))
    if not project:
        project = Project(
            name="context-workflow-tests",
            root_path=str(workspace.root),
            root_key=root_key,
        )
        session.add(project)
        session.flush()
    project.archived_at = None
    return project


def _merge_snapshot(payload: dict, research: bool) -> dict:
    memory = payload["existing_memory"]
    dialogue = payload["new_dialogue"]
    if research:
        assistant = dialogue[-1]
        memory["outcomes"] = [
            *memory["outcomes"],
            {
                "text": "缓存与结构化记忆方案已完成业务验证",
                "source_message_id": assistant["message_id"],
            },
        ][-8:]
        return memory

    prefixes = {
        "目标：": "goals",
        "偏好：": "preferences",
        "约束：": "constraints",
        "决策：": "decisions",
        "事实：": "facts",
        "实体：": "entities",
        "待办：": "open_items",
    }
    for message in dialogue:
        if message["role"] != "user":
            continue
        content = message["content"]
        if content.startswith("决策更正："):
            memory["decisions"] = [
                {
                    "text": content.removeprefix("决策更正："),
                    "source_message_id": message["message_id"],
                }
            ]
            continue
        if content.startswith("待办已解决："):
            memory["open_items"] = []
            continue
        for prefix, category in prefixes.items():
            if content.startswith(prefix):
                item = {
                    "text": content.removeprefix(prefix),
                    "source_message_id": message["message_id"],
                }
                if category in {"entities", "open_items"}:
                    if item["text"] not in {stored["text"] for stored in memory[category]}:
                        memory[category] = [*memory[category], item]
                else:
                    memory[category] = [item]
                break
    return memory


def _add_turn(conversation_id: str, user_content: str, assistant_content: str) -> tuple[str, str]:
    with SessionLocal() as session:
        user = Message(
            conversation_id=conversation_id,
            role="user",
            content=user_content,
            status="succeeded",
        )
        assistant = Message(
            conversation_id=conversation_id,
            role="assistant",
            content=assistant_content,
            status="succeeded",
        )
        session.add_all([user, assistant])
        session.flush()
        conversation = session.get(Conversation, conversation_id)
        project = session.get(Project, conversation.project_id)
        session.add(
            ConversationRun(
                conversation_id=conversation_id,
                user_message_id=user.id,
                assistant_message_id=assistant.id,
                status="succeeded",
                stage="done",
                model_profile_id=conversation.chat_profile_id,
                scope_json=RunScopeSnapshot().model_dump_json(),
                workspace_root=project.root_path,
            )
        )
        session.commit()
        return user.id, assistant.id


@pytest.mark.asyncio
async def test_twenty_turn_project_memory_correction_and_research_outcome(monkeypatch):
    init_database()
    with SessionLocal() as session:
        profile = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
        assert profile
        knowledge_base = KnowledgeBase(name=f"context-workflow-{uuid4()}")
        session.add(knowledge_base)
        session.flush()
        project = _project(session)
        conversation = Conversation(
            project_id=project.id,
            chat_profile_id=profile.id,
        )
        session.add(conversation)
        session.commit()
        conversation_id = conversation.id
        knowledge_base_id = knowledge_base.id
        session.expunge(profile)

    model_requests: list[list[dict[str, str]]] = []

    class MemoryClient:
        def __init__(self, _profile):
            pass

        @staticmethod
        async def complete_with_usage(messages, **kwargs):
            assert kwargs["temperature"] == 0
            assert kwargs["thinking_enabled"] is False
            assert kwargs["response_format"] == {"type": "json_object"}
            model_requests.append(messages)
            payload = json.loads(messages[1]["content"])
            snapshot = _merge_snapshot(payload, "Deep Research" in messages[0]["content"])
            return json.dumps(snapshot, ensure_ascii=False), {
                "input_tokens": 100,
                "output_tokens": 20,
                "cached_input_tokens": 40,
            }

    monkeypatch.setattr("app.features.chat.memory.ModelClient", MemoryClient)
    turns = [
        ("目标：完成轻量上下文系统", "已记录目标"),
        ("偏好：回答使用中文", "后续使用中文"),
        ("约束：新文件不得超过 500 行", "会控制文件规模"),
        ("决策：采用固定 2K 记忆", "暂按固定容量"),
        ("事实：本地模型后续会使用 64K 以上窗口", "已记录模型条件"),
        ("实体：ContextPanel", "将保留该前端入口"),
        ("待办：确认记忆容量", "等待确认"),
        ("继续检查预算借用", "预算借用已检查"),
        ("继续检查工具上下文", "工具上下文已检查"),
        ("继续检查缓存命中", "缓存命中已检查"),
        ("检查 Artifact 生命周期", "生命周期已检查"),
        ("检查失败路径", "失败路径已检查"),
        ("检查并发边界", "并发边界已检查"),
        ("检查手动压缩", "手动压缩已检查"),
        ("检查自动维护", "自动维护已检查"),
        ("检查 UI 刷新", "刷新策略已检查"),
        ("检查工具遥测", "遥测已检查"),
        ("检查实际上下文顺序", "顺序已检查"),
        ("决策更正：采用自适应 4K～8K 记忆，废弃固定 2K", "已按新决策执行"),
        ("待办已解决：记忆容量已确认", "该事项已完成"),
    ]

    try:
        automatic_statuses = []
        for user_content, assistant_content in turns:
            _add_turn(conversation_id, user_content, assistant_content)
            result = await maintain_conversation_memory(conversation_id, profile)
            automatic_statuses.append(result.status)

        assert automatic_statuses.count("compacted") == 3
        with SessionLocal() as session:
            conversation = session.get(Conversation, conversation_id)
            knowledge_base = session.get(KnowledgeBase, knowledge_base_id)
            assert conversation and knowledge_base
            before_refresh = prepare_chat_context(
                session,
                knowledge_scopes=(),
                conversation=conversation,
                profile=profile,
                current_content="请给出当前最终方案",
                thinking_effort="off",
                folder_ids=[],
            )
        serialized_before = json.dumps(before_refresh.messages, ensure_ascii=False)
        assert "采用固定 2K 记忆" in serialized_before
        assert "采用自适应 4K～8K 记忆" in serialized_before
        assert serialized_before.index("采用固定 2K 记忆") < serialized_before.index("采用自适应 4K～8K 记忆")

        refreshed = await maintain_conversation_memory(conversation_id, profile, force=True)
        assert refreshed.status == "compacted"
        with SessionLocal() as session:
            conversation = session.get(Conversation, conversation_id)
            knowledge_base = session.get(KnowledgeBase, knowledge_base_id)
            assert conversation and knowledge_base
            memory = ConversationMemoryV2.model_validate_json(conversation.memory_json)
            assert [item.text for item in memory.decisions] == [
                "采用自适应 4K～8K 记忆，废弃固定 2K"
            ]
            assert memory.open_items == []
            assert memory.goals[0].text == "完成轻量上下文系统"
            assert memory.constraints[0].text == "新文件不得超过 500 行"
            prepared = prepare_chat_context(
                session,
                knowledge_scopes=(),
                conversation=conversation,
                profile=profile,
                current_content="继续实现",
                thinking_effort="off",
                folder_ids=[],
            )
        serialized_after = json.dumps(prepared.messages, ensure_ascii=False)
        assert "采用固定 2K 记忆" not in serialized_after
        assert "采用自适应 4K～8K 记忆" in serialized_after
        dialogue = [item for item in prepared.messages if item["role"] != "system"]
        assert len(dialogue) == 5

        research_user_id, research_assistant_id = _add_turn(
            conversation_id,
            "研究缓存和记忆方案的业务效果",
            "完整研究报告" * 2_000,
        )
        with SessionLocal() as session:
            assistant = session.get(Message, research_assistant_id)
            assistant.report_summary = "缓存与结构化记忆方案已完成业务验证"
            session.commit()
        outcome = await merge_research_outcome(
            conversation_id,
            profile,
            research_user_id,
            research_assistant_id,
        )
        assert outcome.status == "refreshed"
        with SessionLocal() as session:
            stored = session.get(Conversation, conversation_id)
            memory = ConversationMemoryV2.model_validate_json(stored.memory_json)
        assert len(memory.outcomes) == 1
        assert memory.outcomes[0].source_message_id == research_assistant_id
        assert "完整研究报告" not in json.dumps(memory.model_dump(), ensure_ascii=False)
        assert "完整研究报告" not in model_requests[-1][1]["content"]
    finally:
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
            knowledge_base = session.get(KnowledgeBase, knowledge_base_id)
            if knowledge_base:
                session.delete(knowledge_base)
            session.commit()
