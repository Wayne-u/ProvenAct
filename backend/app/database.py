from collections.abc import Generator

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()
settings.ensure_directories()
engine = create_engine(settings.database_url, connect_args={"check_same_thread": False})


@event.listens_for(engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    dbapi_connection.execute("PRAGMA foreign_keys = ON")
    dbapi_connection.execute("PRAGMA journal_mode = WAL")
    dbapi_connection.execute("PRAGMA busy_timeout = 5000")
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_session() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        yield session


def init_database() -> None:
    from . import models  # noqa: F401
    from .features.chat import models as chat_models  # noqa: F401
    from .features.agent import models as agent_models  # noqa: F401

    Base.metadata.create_all(engine)
    migrate_database()
    seed_model_profiles()
    initialize_knowledge_base_profiles()
    from .features.rag.folders import initialize_folder_structure

    initialize_folder_structure()
    from .features.auth import bootstrap_admin

    bootstrap_admin()


def migrate_database() -> None:
    inspector = inspect(engine)
    conversation_columns = {column["name"] for column in inspector.get_columns("conversations")}
    conversation_additions = {
        "chat_profile_id": "VARCHAR(36)",
        "thinking_enabled": "BOOLEAN NOT NULL DEFAULT 0",
        "thinking_effort": "VARCHAR(16) NOT NULL DEFAULT 'medium'",
        "active_retrieval_folder_ids_json": "TEXT NOT NULL DEFAULT '[]'",
        "summary_text": "TEXT NOT NULL DEFAULT ''",
        "summary_until_message_id": "VARCHAR(36)",
    }
    message_columns = {column["name"] for column in inspector.get_columns("messages")}
    message_additions = {
        "status": "VARCHAR(24) NOT NULL DEFAULT 'succeeded'",
        "error": "TEXT",
        "model_label": "VARCHAR(360) NOT NULL DEFAULT ''",
        "retrieval_folder_ids_json": "TEXT NOT NULL DEFAULT '[]'",
        "scope_source": "VARCHAR(24) NOT NULL DEFAULT 'default'",
        "failure_stage": "VARCHAR(32)",
        "locally_retryable": "BOOLEAN NOT NULL DEFAULT 0",
        "report_summary": "TEXT NOT NULL DEFAULT ''",
    }
    table_additions = {
        "model_profiles": {
            "context_window": "INTEGER",
            "max_output_tokens": "INTEGER",
        },
        "knowledge_bases": {
            "planner_profile_id": "VARCHAR(36)",
            "local_fallback_profile_id": "VARCHAR(36)",
        },
        "documents": {
            "primary_folder_id": "VARCHAR(36)",
            "import_source_id": "VARCHAR(36)",
            "source_relative_path": "TEXT",
            "deleted_at": "DATETIME",
            "purge_after": "DATETIME",
        },
        "document_folders": {
            "deleted_at": "DATETIME",
            "purge_after": "DATETIME",
        },
        "evaluation_cases": {
            "answerable": "BOOLEAN NOT NULL DEFAULT 1",
            "expected_document_ids_json": "TEXT NOT NULL DEFAULT '[]'",
            "expected_evidence_texts_json": "TEXT NOT NULL DEFAULT '[]'",
            "retrieval_folder_ids_json": "TEXT NOT NULL DEFAULT '[]'",
            "tags_json": "TEXT NOT NULL DEFAULT '[]'",
            "notes": "TEXT NOT NULL DEFAULT ''",
            "status": "VARCHAR(24) NOT NULL DEFAULT 'draft'",
        },
    }
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version VARCHAR(120) PRIMARY KEY)"
        )
        conversation_runs_migration = "20260714_conversation_runs_v1"
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (conversation_runs_migration,),
        ).first()
        if not migrated:
            from .features.agent.models import (
                AgentEvent,
                AgentResearchSubtask,
                AgentTask,
                AgentToolExecution,
            )
            from .features.chat.models import (
                ConversationRun,
                ResearchStep,
                RunEvent,
                ToolExecution,
            )
            from .models import Conversation, Message

            connection.exec_driver_sql("DELETE FROM ingestion_jobs WHERE job_type = 'chat'")
            for table in (
                RunEvent.__table__,
                ToolExecution.__table__,
                ResearchStep.__table__,
                ConversationRun.__table__,
                AgentToolExecution.__table__,
                AgentEvent.__table__,
                AgentResearchSubtask.__table__,
                AgentTask.__table__,
                Message.__table__,
                Conversation.__table__,
            ):
                table.drop(connection, checkfirst=True)
            for table in (
                Conversation.__table__,
                Message.__table__,
                ConversationRun.__table__,
                ResearchStep.__table__,
                ToolExecution.__table__,
                RunEvent.__table__,
                AgentTask.__table__,
                AgentResearchSubtask.__table__,
                AgentEvent.__table__,
                AgentToolExecution.__table__,
            ):
                table.create(connection)
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (conversation_runs_migration,),
            )
        current_inspector = inspect(connection)
        conversation_columns = {
            column["name"] for column in current_inspector.get_columns("conversations")
        }
        message_columns = {
            column["name"] for column in current_inspector.get_columns("messages")
        }
        agent_parallel_migration = "20260713_parallel_agent_v2"
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (agent_parallel_migration,),
        ).first()
        if not migrated:
            from .features.agent.models import (
                AgentEvent,
                AgentResearchSubtask,
                AgentTask,
                AgentToolExecution,
            )

            for table in (
                AgentToolExecution.__table__,
                AgentEvent.__table__,
                AgentResearchSubtask.__table__,
                AgentTask.__table__,
            ):
                table.drop(connection, checkfirst=True)
            for table in (
                AgentTask.__table__,
                AgentResearchSubtask.__table__,
                AgentEvent.__table__,
                AgentToolExecution.__table__,
            ):
                table.create(connection)
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (agent_parallel_migration,),
            )
        for name, definition in conversation_additions.items():
            if name not in conversation_columns:
                connection.exec_driver_sql(
                    f"ALTER TABLE conversations ADD COLUMN {name} {definition}"
                )
        for name, definition in message_additions.items():
            if name not in message_columns:
                connection.exec_driver_sql(f"ALTER TABLE messages ADD COLUMN {name} {definition}")
        for table, additions in table_additions.items():
            if table not in inspector.get_table_names():
                continue
            columns = {column["name"] for column in inspector.get_columns(table)}
            for name, definition in additions.items():
                if name not in columns:
                    connection.exec_driver_sql(
                        f"ALTER TABLE {table} ADD COLUMN {name} {definition}"
                    )
        obsolete_columns = {
            "evaluation_cases": (
                "relevant_document_ids_json",
                "relevant_chunk_ids_json",
            ),
            "evaluation_runs": ("results_json",),
        }
        for table, names in obsolete_columns.items():
            if table not in inspector.get_table_names():
                continue
            columns = {column["name"] for column in inspect(engine).get_columns(table)}
            for name in names:
                if name in columns:
                    connection.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN {name}")
        connection.exec_driver_sql(
            "UPDATE messages SET status = 'failed', error = '模型未返回正文，请重新发送' "
            "WHERE role = 'assistant' AND trim(content) = '' AND status = 'succeeded'"
        )
        connection.exec_driver_sql(
            "UPDATE messages SET model_label = COALESCE(("
            "SELECT model_profiles.name || ' · ' || model_profiles.model "
            "FROM conversations JOIN model_profiles "
            "ON model_profiles.id = conversations.chat_profile_id "
            "WHERE conversations.id = messages.conversation_id), '') "
            "WHERE role = 'assistant' AND model_label = ''"
        )
        connection.exec_driver_sql(
            "UPDATE model_profiles SET context_window = "
            "CASE WHEN lower(base_url) LIKE '%localhost%' OR lower(base_url) LIKE '%127.0.0.1%' "
            "THEN 12000 ELSE 200000 END "
            "WHERE kind = 'chat' AND context_window IS NULL"
        )
        remote_context_migration = "20260713_remote_context_defaults"
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (remote_context_migration,),
        ).first()
        if not migrated:
            connection.exec_driver_sql(
                "UPDATE model_profiles SET context_window = 200000 "
                "WHERE kind = 'chat' AND context_window = 12000 "
                "AND provider IN ('deepseek', 'opencode_go', 'openai', 'siliconflow')"
            )
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (remote_context_migration,),
            )
        connection.exec_driver_sql(
            "UPDATE model_profiles SET max_output_tokens = "
            "CASE WHEN lower(base_url) LIKE '%localhost%' OR lower(base_url) LIKE '%127.0.0.1%' "
            "THEN 4096 ELSE 16000 END WHERE kind = 'chat' AND max_output_tokens IS NULL"
        )
        connection.exec_driver_sql(
            "UPDATE model_profiles SET model = 'qwen3-embedding:0.6b-rag' "
            "WHERE kind = 'embedding' AND model = 'qwen3-embedding:0.6b' "
            "AND (lower(base_url) LIKE '%localhost%' OR lower(base_url) LIKE '%127.0.0.1%')"
        )


def seed_model_profiles() -> None:
    from sqlalchemy import select

    from .models import ModelProfile

    with SessionLocal() as session:
        if session.scalar(select(ModelProfile.id).limit(1)):
            return
        session.add_all(
            [
                ModelProfile(
                    name="Ollama Chat",
                    kind="chat",
                    provider="openai_compatible",
                    base_url=settings.ollama_base_url,
                    model=settings.chat_model,
                    context_window=12000,
                    max_output_tokens=4096,
                    is_default=True,
                ),
                ModelProfile(
                    name="Ollama Embedding",
                    kind="embedding",
                    provider="openai_compatible",
                    base_url=settings.ollama_base_url,
                    model=settings.embedding_model,
                    dimensions=settings.embedding_dimensions,
                    is_default=True,
                ),
            ]
        )
        session.commit()


def initialize_knowledge_base_profiles() -> None:
    from sqlalchemy import select

    from .models import KnowledgeBase, ModelProfile

    with SessionLocal() as session:
        chat_profiles = list(
            session.scalars(select(ModelProfile).where(ModelProfile.kind == "chat"))
        )
        remote = next(
            (
                profile
                for profile in chat_profiles
                if "localhost" not in profile.base_url.lower()
                and "127.0.0.1" not in profile.base_url.lower()
                and profile.is_default
            ),
            next(
                (
                    profile
                    for profile in chat_profiles
                    if "localhost" not in profile.base_url.lower()
                    and "127.0.0.1" not in profile.base_url.lower()
                ),
                None,
            ),
        )
        local = next(
            (
                profile
                for profile in chat_profiles
                if "localhost" in profile.base_url.lower()
                or "127.0.0.1" in profile.base_url.lower()
            ),
            None,
        )
        changed = False
        for knowledge_base in session.scalars(select(KnowledgeBase)):
            if not knowledge_base.planner_profile_id and remote:
                knowledge_base.planner_profile_id = remote.id
                changed = True
            if not knowledge_base.local_fallback_profile_id and local:
                knowledge_base.local_fallback_profile_id = local.id
                changed = True
        if changed:
            session.commit()
