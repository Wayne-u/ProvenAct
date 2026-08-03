import json
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, inspect, select

from app.features.chat.context.budget import prepare_chat_context
from app.features.chat.context.models import ContextGeneration, ConversationBranch
from app.features.chat.context.store import initialize_conversation_context
from app.features.chat.runs.models import ConversationRun
from app.features.chat.scope import RunScopeSnapshot
from app.features.projects.models import Project
from app.persistence.database import SessionLocal, init_database
from app.persistence.context_generation_migration import MIGRATION, migrate_context_generations
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.workspace.paths import Workspace


def _create_conversation(session, tmp_path: Path):
    workspace = Workspace.open(str(tmp_path))
    profile = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
    project = Project(
        name=f"context-{uuid4()}",
        root_path=str(workspace.root),
        root_key=str(workspace.root).casefold(),
    )
    session.add(project)
    session.flush()
    conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
    session.add(conversation)
    session.flush()
    generation = initialize_conversation_context(session, conversation)
    session.flush()
    return project, profile, conversation, generation


def test_context_initialization_creates_private_root_generation(tmp_path: Path):
    init_database()
    with SessionLocal() as session:
        _project, _profile, conversation, generation = _create_conversation(
            session, tmp_path
        )
        branch = session.get(ConversationBranch, conversation.current_branch_id)

        assert branch.conversation_id == conversation.id
        assert branch.current_generation_id == generation.id
        assert generation.generation == 1
        assert generation.reason == "initial"
        assert generation.target_ratio == 35
        assert conversation.next_message_seq == 1
        assert conversation.current_generation_id == generation.id


def test_context_builder_has_no_fixed_recent_turn_limit(tmp_path: Path):
    init_database()
    with SessionLocal() as session:
        project, profile, conversation, generation = _create_conversation(session, tmp_path)
        message_ids = []
        for turn in range(8):
            user = Message(
                conversation_id=conversation.id,
                branch_id=conversation.current_branch_id,
                seq=turn * 2 + 1,
                role="user",
                content=f"用户问题 {turn + 1}",
            )
            assistant = Message(
                conversation_id=conversation.id,
                branch_id=conversation.current_branch_id,
                seq=turn * 2 + 2,
                role="assistant",
                content=f"助手回答 {turn + 1}",
            )
            session.add_all([user, assistant])
            session.flush()
            message_ids.extend([user.id, assistant.id])
            session.add(
                ConversationRun(
                    conversation_id=conversation.id,
                    branch_id=conversation.current_branch_id,
                    user_message_id=user.id,
                    assistant_message_id=assistant.id,
                    status="succeeded",
                    stage="done",
                    model_profile_id=profile.id,
                    scope_json=RunScopeSnapshot().model_dump_json(),
                    workspace_root=project.root_path,
                )
            )
        generation.raw_tail_message_ids_json = json.dumps(message_ids)
        conversation.next_message_seq = 17
        session.flush()

        prepared = prepare_chat_context(
            session,
            knowledge_scopes=(),
            conversation=conversation,
            profile=profile,
            current_content="继续",
            folder_ids=[],
            workspace_root=project.root_path,
        )

        dialogue = [message for message in prepared.messages if message["role"] != "system"]
        assert [message["content"] for message in dialogue[:-1:2]] == [
            f"用户问题 {turn}" for turn in range(1, 9)
        ]
        assert dialogue[-1]["content"] == "继续"
        assert session.scalar(
            select(ContextGeneration).where(ContextGeneration.id == generation.id)
        )


def test_legacy_memory_migration_preserves_raw_messages(tmp_path: Path):
    migration_engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with migration_engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE schema_migrations (version VARCHAR(120) PRIMARY KEY)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE conversations (id VARCHAR(36) PRIMARY KEY, created_at DATETIME, "
            "memory_json TEXT, memory_until_message_id VARCHAR(36), memory_revision INTEGER)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE messages (id VARCHAR(36) PRIMARY KEY, conversation_id VARCHAR(36), "
            "created_at DATETIME)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE conversation_runs (id VARCHAR(36) PRIMARY KEY, "
            "conversation_id VARCHAR(36))"
        )
        ConversationBranch.__table__.create(connection)
        ContextGeneration.__table__.create(connection)
        connection.exec_driver_sql(
            "INSERT INTO conversations VALUES ('conversation', CURRENT_TIMESTAMP, '{}', NULL, 4)"
        )
        connection.exec_driver_sql(
            "INSERT INTO messages VALUES ('first', 'conversation', '2026-01-01')"
        )
        connection.exec_driver_sql(
            "INSERT INTO messages VALUES ('second', 'conversation', '2026-01-02')"
        )
        connection.exec_driver_sql(
            "INSERT INTO conversation_runs VALUES ('run', 'conversation')"
        )

        migrate_context_generations(connection)

        columns = {
            item["name"] for item in inspect(connection).get_columns("conversations")
        }
        conversation = connection.exec_driver_sql(
            "SELECT current_branch_id, current_generation_id, next_message_seq "
            "FROM conversations WHERE id = 'conversation'"
        ).one()
        messages = connection.exec_driver_sql(
            "SELECT id, branch_id, seq FROM messages ORDER BY seq"
        ).all()
        generation = connection.exec_driver_sql(
            "SELECT raw_tail_message_ids_json FROM context_generations"
        ).scalar_one()

        assert not {"memory_json", "memory_until_message_id", "memory_revision"} & columns
        assert conversation[0] and conversation[1]
        assert conversation[2] == 3
        assert messages == [
            ("first", conversation[0], 1),
            ("second", conversation[0], 2),
        ]
        assert json.loads(generation) == ["first", "second"]
        assert connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?", (MIGRATION,)
        ).one()
