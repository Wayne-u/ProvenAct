from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from app.persistence.base import Base
from app.persistence.database import register_models
from app.persistence.schema import (
    CURRENT_SCHEMA,
    LATEST_LEGACY_SCHEMA,
    ensure_database_schema,
)


def _engine(path: Path):
    return create_engine(
        f"sqlite:///{path.as_posix()}",
        connect_args={"check_same_thread": False},
    )


def _markers(engine) -> set[str]:
    with engine.connect() as connection:
        return {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT version FROM schema_migrations"
            )
        }


def test_fresh_database_creates_only_the_current_schema(tmp_path: Path):
    register_models()
    target = _engine(tmp_path / "fresh.db")
    try:
        ensure_database_schema(target, Base.metadata)

        assert set(Base.metadata.tables) <= set(inspect(target).get_table_names())
        assert _markers(target) == {CURRENT_SCHEMA}
    finally:
        target.dispose()


def test_latest_legacy_schema_is_adopted_without_transforming_data(tmp_path: Path):
    register_models()
    target = _engine(tmp_path / "current.db")
    try:
        Base.metadata.create_all(target)
        with target.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE schema_migrations (version VARCHAR(120) PRIMARY KEY)"
            )
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (LATEST_LEGACY_SCHEMA,),
            )

        ensure_database_schema(target, Base.metadata)
        ensure_database_schema(target, Base.metadata)

        assert _markers(target) == {LATEST_LEGACY_SCHEMA, CURRENT_SCHEMA}
    finally:
        target.dispose()


def test_older_database_is_rejected_instead_of_implicitly_migrated(tmp_path: Path):
    register_models()
    target = _engine(tmp_path / "old.db")
    try:
        with target.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY)")
            connection.exec_driver_sql(
                "CREATE TABLE schema_migrations (version VARCHAR(120) PRIMARY KEY)"
            )
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES ('20260714_chat_system_v2')"
            )

        with pytest.raises(RuntimeError, match="数据库版本过旧"):
            ensure_database_schema(target, Base.metadata)
    finally:
        target.dispose()


def test_corrupt_current_schema_is_rejected(tmp_path: Path):
    register_models()
    target = _engine(tmp_path / "corrupt.db")
    try:
        with target.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY)")
            connection.exec_driver_sql(
                "CREATE TABLE schema_migrations (version VARCHAR(120) PRIMARY KEY)"
            )
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (CURRENT_SCHEMA,),
            )

        with pytest.raises(RuntimeError, match="不是当前版本"):
            ensure_database_schema(target, Base.metadata)
    finally:
        target.dispose()
