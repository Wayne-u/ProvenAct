from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.features.chat.context.store import initialize_conversation_context
from app.features.chat.runs.models import ConversationRun
from app.features.chat.runs.lifecycle import create_conversation_run
from app.features.chat.api.schemas import RunCreate
from app.features.chat.scope import ScopeError
from app.features.projects.models import Project
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.workspace.paths import Workspace


def test_run_creation_context_cas_conflict_rolls_back(monkeypatch, tmp_path: Path):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    monkeypatch.setattr(
        "app.features.chat.runs.lifecycle.prepare_chat_context",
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
            name=f"create-cas-project-{uuid4()}",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        stale_session.add_all([profile, project])
        stale_session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        stale_session.add(conversation)
        stale_session.flush()
        initialize_conversation_context(stale_session, conversation)
        stale_session.commit()

        with SessionLocal() as winner_session:
            winner_session.execute(
                update(Conversation)
                .where(Conversation.id == conversation.id)
                .values(context_revision=conversation.context_revision + 1)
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
        ids = (conversation.id, project.id, profile.id)

    with SessionLocal() as session:
        saved = session.get(Conversation, ids[0])
        assert saved.context_revision == 1
        assert saved.next_message_seq == 1
        assert not session.scalar(
            select(ConversationRun).where(ConversationRun.conversation_id == ids[0])
        )
        assert not session.scalar(select(Message).where(Message.conversation_id == ids[0]))
        session.delete(saved)
        session.delete(session.get(Project, ids[1]))
        session.delete(session.get(ModelProfile, ids[2]))
        session.commit()
