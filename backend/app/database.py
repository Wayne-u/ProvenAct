from collections.abc import Generator

from sqlalchemy import create_engine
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

    Base.metadata.create_all(engine)
    seed_model_profiles()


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

