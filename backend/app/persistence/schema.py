from __future__ import annotations

from sqlalchemy import inspect
from sqlalchemy.engine import Engine
from sqlalchemy.sql.schema import MetaData


CURRENT_SCHEMA = "20260804_current_schema_v1"
LATEST_LEGACY_SCHEMA = "20260803_runtime_task_notifications_v1"
SCHEMA_TABLE = "schema_migrations"


def _markers(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        return {
            str(row[0])
            for row in connection.exec_driver_sql(
                f"SELECT version FROM {SCHEMA_TABLE}"
            )
        }


def _validate_current_schema(engine: Engine, metadata: MetaData) -> None:
    inspector = inspect(engine)
    actual_tables = set(inspector.get_table_names())
    expected_tables = set(metadata.tables)
    missing_tables = sorted(expected_tables - actual_tables)
    missing_columns = {
        table: sorted(
            {column.name for column in metadata.tables[table].columns}
            - {column["name"] for column in inspector.get_columns(table)}
        )
        for table in sorted(expected_tables & actual_tables)
    }
    missing_columns = {
        table: columns for table, columns in missing_columns.items() if columns
    }
    if missing_tables or missing_columns:
        raise RuntimeError(
            "数据库 Schema 不是当前版本："
            f"missing_tables={missing_tables}, missing_columns={missing_columns}"
        )
    with engine.connect() as connection:
        violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(f"数据库外键校验失败：{violations[:5]}")


def ensure_database_schema(engine: Engine, metadata: MetaData) -> None:
    tables = set(inspect(engine).get_table_names())
    application_tables = tables - {SCHEMA_TABLE}
    if not application_tables:
        metadata.create_all(engine)
        with engine.begin() as connection:
            connection.exec_driver_sql(
                f"CREATE TABLE IF NOT EXISTS {SCHEMA_TABLE} "
                "(version VARCHAR(120) PRIMARY KEY)"
            )
            connection.exec_driver_sql(
                f"INSERT OR IGNORE INTO {SCHEMA_TABLE} (version) VALUES (?)",
                (CURRENT_SCHEMA,),
            )
        return

    if SCHEMA_TABLE not in tables:
        raise RuntimeError("数据库缺少 Schema 版本标记，拒绝自动兼容")
    markers = _markers(engine)
    if CURRENT_SCHEMA not in markers and LATEST_LEGACY_SCHEMA not in markers:
        raise RuntimeError("数据库版本过旧，请先使用受支持版本完成一次性迁移")
    _validate_current_schema(engine, metadata)
    if CURRENT_SCHEMA not in markers:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                f"INSERT INTO {SCHEMA_TABLE} (version) VALUES (?)",
                (CURRENT_SCHEMA,),
            )
