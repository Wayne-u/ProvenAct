from collections.abc import Generator

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()
settings.ensure_directories()
engine = create_engine(settings.database_url, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_session() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        yield session


def init_database() -> None:
    from . import models  # noqa: F401
    from .features.agent import models as agent_models  # noqa: F401

    Base.metadata.create_all(engine)
    migrate_database()
    seed_model_profiles()
    from .features.auth import bootstrap_admin

    bootstrap_admin()


def migrate_database() -> None:
    conversation_columns = {
        column["name"] for column in inspect(engine).get_columns("conversations")
    }
    conversation_additions = {
        "chat_profile_id": "VARCHAR(36)",
        "thinking_enabled": "BOOLEAN NOT NULL DEFAULT 0",
        "thinking_effort": "VARCHAR(16) NOT NULL DEFAULT 'medium'",
    }
    message_columns = {column["name"] for column in inspect(engine).get_columns("messages")}
    message_additions = {
        "status": "VARCHAR(24) NOT NULL DEFAULT 'succeeded'",
        "error": "TEXT",
        "model_label": "VARCHAR(360) NOT NULL DEFAULT ''",
    }
    with engine.begin() as connection:
        for name, definition in conversation_additions.items():
            if name not in conversation_columns:
                connection.exec_driver_sql(
                    f"ALTER TABLE conversations ADD COLUMN {name} {definition}"
                )
        for name, definition in message_additions.items():
            if name not in message_columns:
                connection.exec_driver_sql(f"ALTER TABLE messages ADD COLUMN {name} {definition}")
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
