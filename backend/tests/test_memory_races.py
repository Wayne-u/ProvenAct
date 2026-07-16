import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, update

from app.features.chat.memory import (
    MemoryConflictError,
    MemoryMaintenanceError,
    MemoryMaintenanceResult,
    merge_research_outcome,
)
from app.features.chat.memory_schema import ConversationMemoryV2
from app.features.chat.models import ConversationRun, RunEvent
from app.features.chat.router import restart_run
from app.features.chat.run_creation import create_conversation_run
from app.features.chat.schemas import RunCreate
from app.features.chat.scope import RunScopeSnapshot, ScopeError
from app.features.chat.service import record_memory_maintenance
from app.features.projects.models import Project
from app.core.config import get_settings
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import (
    EMPTY_CONVERSATION_MEMORY,
    Conversation,
    Message,
    ModelProfile,
)
from app.runtime.tool_artifacts import delete_run_artifacts, persist_large_tool_output
from app.runtime.workspace.paths import Workspace


@pytest.mark.asyncio
async def test_restart_invalidates_inflight_research_memory_merge(
    monkeypatch, tmp_path: Path
):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    generation_started = asyncio.Event()
    release_generation = asyncio.Event()

    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"memory-race-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="memory-race-test",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name="memory-race-project",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        session.add(conversation)
        session.flush()
        user = Message(
            conversation_id=conversation.id,
            role="user",
            content="研究这个实现",
            status="succeeded",
        )
        assistant = Message(
            conversation_id=conversation.id,
            role="assistant",
            content="完整研究报告",
            report_summary="研究结论摘要",
            status="succeeded",
        )
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            mode="deep_research",
            status="succeeded",
            stage="done",
            model_profile_id=profile.id,
            scope_json=RunScopeSnapshot().model_dump_json(),
            workspace_root=str(workspace.root),
        )
        session.add(run)
        session.commit()
        ids = {
            "profile": profile.id,
            "project": project.id,
            "conversation": conversation.id,
            "user": user.id,
            "assistant": assistant.id,
            "run": run.id,
        }

    async def delayed_generation(*_args, **_kwargs):
        generation_started.set()
        await release_generation.wait()
        return ConversationMemoryV2.model_validate(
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
                        "text": "旧研究结论",
                        "source_message_id": ids["assistant"],
                    }
                ],
            }
        ), {}

    monkeypatch.setattr(
        "app.features.chat.memory._generate_memory", delayed_generation
    )
    merge_task = asyncio.create_task(
        merge_research_outcome(
            ids["conversation"],
            profile,
            ids["user"],
            ids["assistant"],
        )
    )
    await generation_started.wait()

    with SessionLocal() as session:
        restarted = restart_run(ids["run"], session)
        assert restarted.status == "queued"

    release_generation.set()
    with pytest.raises(MemoryConflictError, match="其他请求更新"):
        await merge_task

    old_result = MemoryMaintenanceResult(
        "refreshed",
        {"input_tokens": 17, "output_tokens": 3},
        None,
    )
    record_memory_maintenance(
        ids["run"],
        expected_attempt_revision=0,
        result=old_result,
    )
    record_memory_maintenance(
        ids["run"],
        expected_attempt_revision=0,
        error=MemoryMaintenanceError(
            "旧运行维护失败",
            {"input_tokens": 19, "output_tokens": 2},
        ),
    )

    with SessionLocal() as session:
        conversation = session.get(Conversation, ids["conversation"])
        assistant = session.get(Message, ids["assistant"])
        run = session.get(ConversationRun, ids["run"])
        assert conversation.memory_json == EMPTY_CONVERSATION_MEMORY
        assert conversation.memory_until_message_id is None
        assert conversation.memory_revision == 1
        assert assistant.status == "queued"
        assert run.status == "queued"
        assert run.attempt_revision == 1
        assert run.input_tokens == 0
        assert run.output_tokens == 0
        assert not session.scalar(
            select(RunEvent).where(
                RunEvent.run_id == ids["run"],
                RunEvent.event_type == "memory",
            )
        )

    record_memory_maintenance(
        ids["run"],
        expected_attempt_revision=1,
        result=old_result,
    )

    with SessionLocal() as session:
        run = session.get(ConversationRun, ids["run"])
        assert run.input_tokens == 17
        assert run.output_tokens == 3
        assert run.model_calls == 1
        memory_event = session.scalar(
            select(RunEvent).where(
                RunEvent.run_id == ids["run"],
                RunEvent.event_type == "memory",
            )
        )
        assert memory_event.title == "对话记忆已刷新"

    with SessionLocal() as session:
        session.execute(delete(RunEvent).where(RunEvent.run_id == ids["run"]))
        session.delete(session.get(ConversationRun, ids["run"]))
        session.execute(
            delete(Message).where(Message.conversation_id == ids["conversation"])
        )
        session.delete(session.get(Conversation, ids["conversation"]))
        session.delete(session.get(Project, ids["project"]))
        session.delete(session.get(ModelProfile, ids["profile"]))
        session.commit()


def test_restart_memory_cas_failure_preserves_artifacts_and_events(tmp_path: Path):
    init_database()
    workspace = Workspace.open(str(tmp_path))

    with SessionLocal() as stale_session:
        profile = ModelProfile(
            name=f"restart-cas-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="restart-cas-test",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name="restart-cas-project",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        stale_session.add_all([profile, project])
        stale_session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        stale_session.add(conversation)
        stale_session.flush()
        user = Message(
            conversation_id=conversation.id,
            role="user",
            content="研究竞态",
            status="succeeded",
        )
        assistant = Message(
            conversation_id=conversation.id,
            role="assistant",
            content="旧研究报告",
            status="succeeded",
        )
        stale_session.add_all([user, assistant])
        stale_session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            mode="deep_research",
            status="succeeded",
            stage="done",
            model_profile_id=profile.id,
            scope_json=RunScopeSnapshot().model_dump_json(),
            workspace_root=str(workspace.root),
        )
        stale_session.add(run)
        stale_session.flush()
        event = RunEvent(
            run_id=run.id,
            event_type="completed",
            title="旧事件",
        )
        stale_session.add(event)
        stale_session.commit()
        ids = {
            "profile": profile.id,
            "project": project.id,
            "conversation": conversation.id,
            "run": run.id,
        }

        with SessionLocal() as winner_session:
            winner_memory = ConversationMemoryV2.model_validate(
                {
                    "version": 2,
                    "goals": [
                        {
                            "text": "保留并发更新",
                            "source_message_id": user.id,
                        }
                    ],
                    "preferences": [],
                    "constraints": [],
                    "decisions": [],
                    "facts": [],
                    "entities": [],
                    "open_items": [],
                    "outcomes": [],
                }
            ).model_dump_json()
            winner_session.execute(
                update(Conversation)
                .where(Conversation.id == conversation.id)
                .values(memory_json=winner_memory, memory_revision=1)
            )
            winner_session.commit()

        artifact = persist_large_tool_output(
            run.id,
            "restart-cas",
            {"text": "必须保留的旧工具输出" * 100},
            threshold_tokens=1,
        )
        artifact_file = get_settings().data_dir / artifact
        assert artifact_file.is_file()

        with pytest.raises(HTTPException) as exc_info:
            restart_run(run.id, stale_session)
        assert exc_info.value.status_code == 409
        assert artifact_file.is_file()

    try:
        with SessionLocal() as session:
            stored = session.get(Conversation, ids["conversation"])
            assert stored.memory_revision == 1
            assert stored.memory_json == winner_memory
            assert session.scalar(
                select(RunEvent).where(RunEvent.run_id == ids["run"])
            )
            assert session.get(ConversationRun, ids["run"]).status == "succeeded"
    finally:
        delete_run_artifacts([ids["run"]])
        with SessionLocal() as session:
            session.execute(delete(RunEvent).where(RunEvent.run_id == ids["run"]))
            session.execute(
                delete(ConversationRun).where(ConversationRun.id == ids["run"])
            )
            session.execute(
                delete(Message).where(Message.conversation_id == ids["conversation"])
            )
            session.execute(
                delete(Conversation).where(Conversation.id == ids["conversation"])
            )
            session.execute(delete(Project).where(Project.id == ids["project"]))
            session.execute(
                delete(ModelProfile).where(ModelProfile.id == ids["profile"])
            )
            session.commit()


def test_run_creation_memory_cas_conflict_rolls_back(monkeypatch, tmp_path: Path):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    monkeypatch.setattr(
        "app.features.chat.run_creation.prepare_chat_context",
        lambda *_args, **_kwargs: None,
    )

    with SessionLocal() as stale_session:
        profile = ModelProfile(
            name=f"create-cas-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="create-cas-test",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name="create-cas-project",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        stale_session.add_all([profile, project])
        stale_session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        stale_session.add(conversation)
        stale_session.commit()
        ids = {
            "profile": profile.id,
            "project": project.id,
            "conversation": conversation.id,
        }

        with SessionLocal() as winner_session:
            winner_session.execute(
                update(Conversation)
                .where(Conversation.id == conversation.id)
                .values(memory_revision=1)
            )
            winner_session.commit()

        with pytest.raises(ScopeError) as exc_info:
            create_conversation_run(
                stale_session,
                conversation,
                RunCreate(content="基于旧上下文创建运行"),
            )
        assert exc_info.value.code == "conversation_context_changed"
        stale_session.rollback()

    with SessionLocal() as session:
        stored = session.get(Conversation, ids["conversation"])
        assert stored.memory_revision == 1
        assert not session.scalar(
            select(ConversationRun).where(
                ConversationRun.conversation_id == ids["conversation"]
            )
        )
        assert not session.scalar(
            select(Message).where(Message.conversation_id == ids["conversation"])
        )
        session.delete(stored)
        session.delete(session.get(Project, ids["project"]))
        session.delete(session.get(ModelProfile, ids["profile"]))
        session.commit()
