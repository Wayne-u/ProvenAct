from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete

from app.core.config import get_settings
from app.features.chat.models import ConversationRun
from app.features.chat.router import restart_run
from app.features.chat.run_cleanup import delete_conversation_runs
from app.features.chat.scope import RunScopeSnapshot
from app.features.projects.models import Project
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.tool_artifacts import persist_large_tool_output
from app.runtime.workspace.paths import Workspace


def _terminal_run(tmp_path: Path, label: str) -> dict[str, str]:
    init_database()
    workspace = Workspace.open(str(tmp_path))
    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"restart-{label}-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="restart-test",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name=f"restart-{label}",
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
            content="重新运行",
            status="succeeded",
        )
        assistant = Message(
            conversation_id=conversation.id,
            role="assistant",
            content="旧回答",
            status="succeeded",
        )
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            status="succeeded",
            stage="done",
            model_profile_id=profile.id,
            scope_json=RunScopeSnapshot().model_dump_json(),
            workspace_root=str(workspace.root),
            max_tool_calls=16,
        )
        session.add(run)
        session.commit()
        return {
            "profile": profile.id,
            "project": project.id,
            "conversation": conversation.id,
            "run": run.id,
        }


def _artifact(run_id: str) -> Path:
    relative = persist_large_tool_output(
        run_id,
        "old-output",
        {"content": "old" * 100},
        threshold_tokens=1,
    )
    return get_settings().data_dir / relative


def _cleanup(ids: dict[str, str]) -> None:
    with SessionLocal() as session:
        delete_conversation_runs(session, [ids["conversation"]])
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


def test_restart_rejects_older_run_while_newer_run_is_active(tmp_path: Path):
    ids = _terminal_run(tmp_path, "active")
    artifact = _artifact(ids["run"])
    with SessionLocal() as session:
        terminal = session.get(ConversationRun, ids["run"])
        user = Message(
            conversation_id=ids["conversation"],
            role="user",
            content="新运行",
            status="succeeded",
        )
        assistant = Message(
            conversation_id=ids["conversation"],
            role="assistant",
            content="",
            status="queued",
        )
        session.add_all([user, assistant])
        session.flush()
        active = ConversationRun(
            conversation_id=ids["conversation"],
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            status="queued",
            model_profile_id=terminal.model_profile_id,
            scope_json=terminal.scope_json,
            workspace_root=terminal.workspace_root,
        )
        session.add(active)
        session.commit()

    try:
        with SessionLocal() as session:
            with pytest.raises(HTTPException) as exc_info:
                restart_run(ids["run"], session)
            assert exc_info.value.status_code == 409
        assert artifact.is_file()
        with SessionLocal() as session:
            assert session.get(ConversationRun, ids["run"]).status == "succeeded"
    finally:
        _cleanup(ids)


def test_restart_commit_failure_preserves_original_run_and_artifacts(monkeypatch, tmp_path: Path):
    ids = _terminal_run(tmp_path, "rollback")
    artifact = _artifact(ids["run"])
    try:
        with SessionLocal() as session:
            def fail_commit() -> None:
                raise RuntimeError("injected restart commit failure")

            monkeypatch.setattr(session, "commit", fail_commit)
            with pytest.raises(RuntimeError, match="injected restart commit failure"):
                restart_run(ids["run"], session)

        assert artifact.is_file()
        with SessionLocal() as session:
            run = session.get(ConversationRun, ids["run"])
            assert run.status == "succeeded"
            assert not session.query(ConversationRun).filter(
                ConversationRun.retry_of_run_id == ids["run"]
            ).first()
    finally:
        _cleanup(ids)
