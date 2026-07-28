import os
import shutil
import tempfile

import pytest


TEST_DATA_DIR = tempfile.mkdtemp(prefix="local-rag-tests-")
os.environ["RAG_DATA_DIR"] = TEST_DATA_DIR
os.environ["RAG_WORKSPACE_SNAPSHOT_DIR"] = os.path.join(
    TEST_DATA_DIR,
    "workspace-snapshots",
)
os.environ["RAG_PRIVATE_STATE_DIR"] = os.path.join(TEST_DATA_DIR, "private-state")
os.environ["RAG_RUN_BACKGROUND_WORKER"] = "false"
os.environ["RAG_AUTO_START"] = "false"
os.environ["RAG_LOCAL_CHAT_ENABLED"] = "true"
os.environ["RAG_LOCAL_EMBEDDING_ENABLED"] = "true"


@pytest.fixture(autouse=True)
def allow_rag_requests(monkeypatch):
    from app.features.rag.runtime import rag_runtime

    async def ready() -> None:
        return None

    monkeypatch.setattr(rag_runtime, "wait_ready", ready)


@pytest.fixture
def isolated_migration_database(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import sessionmaker

    from app.persistence import database
    from app.persistence.database import Base
    from app.persistence.migrations import runner as migrations

    database_path = tmp_path / "metadata.db"
    isolated_engine = create_engine(
        f"sqlite:///{database_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(isolated_engine, "connect")
    def enable_foreign_keys(dbapi_connection, _connection_record) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys = ON")

    Base.metadata.create_all(isolated_engine)
    with isolated_engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE schema_migrations (version VARCHAR(120) PRIMARY KEY)"
        )
        connection.exec_driver_sql(
            "INSERT INTO schema_migrations (version) VALUES (?)",
            ("20260714_chat_system_v2",),
        )

    settings = SimpleNamespace(
        data_dir=tmp_path,
        artifact_dir=tmp_path / "artifacts",
        local_chat_enabled=True,
        local_embedding_enabled=True,
    )
    monkeypatch.setattr(database, "engine", isolated_engine)
    monkeypatch.setattr(migrations, "engine", isolated_engine)
    monkeypatch.setattr(migrations, "settings", settings)
    yield SimpleNamespace(
        engine=isolated_engine,
        session_factory=sessionmaker(bind=isolated_engine, expire_on_commit=False),
        settings=settings,
        root=tmp_path,
    )
    isolated_engine.dispose()


def pytest_sessionfinish(session, exitstatus):
    del exitstatus
    shutil.rmtree(TEST_DATA_DIR, ignore_errors=True)
