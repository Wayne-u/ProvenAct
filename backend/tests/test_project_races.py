from __future__ import annotations

import asyncio
from threading import Event, Thread

from sqlalchemy import delete, select

from app.features.chat.runs.models import ConversationRun, RunEvent
from app.features.chat.runs.lifecycle import create_conversation_run
from app.features.chat.api.runs import restart_run
from app.features.chat.api.schemas import RunCreate
from app.features.projects.models import Project
from app.features.projects.service import ProjectError, archive_project
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.workspace.paths import Workspace
from tests.context_test_utils import activate_conversation


def test_run_creation_and_project_archive_share_write_claim(monkeypatch, tmp_path):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    with SessionLocal() as session:
        profile = session.scalar(
            select(ModelProfile).where(
                ModelProfile.kind == "chat",
                ModelProfile.is_enabled.is_(True),
            )
        )
        project = Project(
            name="race-project",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add(project)
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)
        session.commit()
        project_id, conversation_id = project.id, conversation.id

    from app.features.chat.runs import lifecycle as run_lifecycle

    original_resolve = run_lifecycle.resolve_run_scope
    claim_reached = Event()
    continue_creation = Event()

    def paused_resolve(*args, **kwargs):
        claim_reached.set()
        assert continue_creation.wait(3)
        return original_resolve(*args, **kwargs)

    monkeypatch.setattr(run_lifecycle, "resolve_run_scope", paused_resolve)
    outcomes: dict[str, str] = {}

    def create_run() -> None:
        with SessionLocal() as session:
            conversation = session.get(Conversation, conversation_id)
            create_conversation_run(
                session,
                conversation,
                RunCreate(content="检查项目并回答"),
            )
            session.commit()
            outcomes["run"] = "created"

    def archive() -> None:
        with SessionLocal() as session:
            try:
                archive_project(session, project_id)
                session.commit()
                outcomes["archive"] = "archived"
            except ProjectError as exc:
                session.rollback()
                outcomes["archive"] = exc.code

    run_thread = Thread(target=create_run)
    run_thread.start()
    assert claim_reached.wait(3)
    archive_thread = Thread(target=archive)
    archive_thread.start()
    continue_creation.set()
    run_thread.join(5)
    archive_thread.join(5)

    assert not run_thread.is_alive()
    assert not archive_thread.is_alive()
    assert outcomes == {"run": "created", "archive": "project_run_active"}

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        run_ids = list(
            session.scalars(
                select(ConversationRun.id).where(
                    ConversationRun.conversation_id == conversation_id
                )
            )
        )
        session.execute(delete(RunEvent).where(RunEvent.run_id.in_(run_ids)))
        session.execute(delete(ConversationRun).where(ConversationRun.id.in_(run_ids)))
        session.execute(delete(Message).where(Message.conversation_id == conversation_id))
        session.delete(conversation)
        session.delete(session.get(Project, project_id))
        session.commit()


def test_run_restart_and_project_archive_share_write_claim(monkeypatch, tmp_path):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    with SessionLocal() as session:
        profile = session.scalar(
            select(ModelProfile).where(
                ModelProfile.kind == "chat",
                ModelProfile.is_enabled.is_(True),
            )
        )
        project = Project(
            name="restart-race-project",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add(project)
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)
        run = create_conversation_run(
            session,
            conversation,
            RunCreate(content="重新检查项目"),
        )
        assert run.shell_policy_json
        assert len(run.shell_policy_hash) == 64
        run.status = "succeeded"
        run.stage = "done"
        session.get(Message, run.assistant_message_id).status = "succeeded"
        session.commit()
        project_id = project.id
        conversation_id = conversation.id
        run_id = run.id

    from app.features.chat.api import runs as chat_router

    original_validate = chat_router.validate_persisted_scope
    claim_reached = Event()
    continue_restart = Event()
    archive_started = Event()

    def paused_validate(*args, **kwargs):
        claim_reached.set()
        assert continue_restart.wait(3)
        return original_validate(*args, **kwargs)

    monkeypatch.setattr(chat_router, "validate_persisted_scope", paused_validate)
    outcomes: dict[str, str] = {}

    def restart() -> None:
        with SessionLocal() as session:
            result = asyncio.run(restart_run(run_id, session))
            outcomes["restart"] = result.status

    def archive() -> None:
        archive_started.set()
        with SessionLocal() as session:
            try:
                archive_project(session, project_id)
                session.commit()
                outcomes["archive"] = "archived"
            except ProjectError as exc:
                session.rollback()
                outcomes["archive"] = exc.code

    restart_thread = Thread(target=restart)
    restart_thread.start()
    assert claim_reached.wait(3)
    archive_thread = Thread(target=archive)
    archive_thread.start()
    assert archive_started.wait(3)
    continue_restart.set()
    restart_thread.join(5)
    archive_thread.join(5)

    assert not restart_thread.is_alive()
    assert not archive_thread.is_alive()
    assert outcomes == {"restart": "queued", "archive": "project_run_active"}

    with SessionLocal() as session:
        run_ids = list(
            session.scalars(
                select(ConversationRun.id).where(
                    ConversationRun.conversation_id == conversation_id
                )
            )
        )
        session.execute(delete(RunEvent).where(RunEvent.run_id.in_(run_ids)))
        session.execute(delete(ConversationRun).where(ConversationRun.id.in_(run_ids)))
        session.execute(delete(Message).where(Message.conversation_id == conversation_id))
        session.execute(
            delete(Conversation).where(Conversation.id == conversation_id)
        )
        session.execute(delete(Project).where(Project.id == project_id))
        session.commit()
