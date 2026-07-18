import shutil
import sqlite3
from pathlib import Path

from sqlalchemy import MetaData, inspect
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.schema import CreateIndex, CreateTable


DEEP_RESEARCH_CUTOVER = "20260718_remove_deep_research_v1"


def rebuild_research_step_tables(
    engine: Engine,
    database_path: Path,
    metadata: MetaData,
) -> None:
    inspector = inspect(engine)
    targets = [
        name
        for name in ("tool_executions", "run_events")
        if name in inspector.get_table_names()
        and "step_id" in {column["name"] for column in inspector.get_columns(name)}
    ]
    if not targets:
        return

    rebuilds: list[tuple[str, str, list[str], list[str]]] = []
    for name in targets:
        temporary = f"{name}__without_research"
        clone = MetaData()
        for table in metadata.tables.values():
            if table.name != name:
                table.to_metadata(clone)
        rebuilt = metadata.tables[name].to_metadata(clone, name=temporary)
        existing = {column["name"] for column in inspector.get_columns(name)}
        columns = [column.name for column in metadata.tables[name].columns if column.name in existing]
        create_table = str(CreateTable(rebuilt).compile(engine))
        create_indexes = [
            str(CreateIndex(index).compile(engine)) for index in metadata.tables[name].indexes
        ]
        rebuilds.append((name, create_table, columns, create_indexes))

    engine.dispose()
    with sqlite3.connect(database_path) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("BEGIN IMMEDIATE")
        for name, create_table, columns, create_indexes in rebuilds:
            temporary = f"{name}__without_research"
            quoted_columns = ", ".join(f'"{column}"' for column in columns)
            connection.execute(f'DROP TABLE IF EXISTS "{temporary}"')
            connection.execute(create_table)
            connection.execute(
                f'INSERT INTO "{temporary}" ({quoted_columns}) '
                f'SELECT {quoted_columns} FROM "{name}"'
            )
            connection.execute(f'DROP TABLE "{name}"')
            connection.execute(f'ALTER TABLE "{temporary}" RENAME TO "{name}"')
            for create_index in create_indexes:
                connection.execute(create_index)
        connection.commit()
        connection.execute("PRAGMA foreign_keys = ON")
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(f"Deep Research 表重建后外键校验失败: {violations[:3]}")


def remove_deep_research(connection: Connection, artifact_dir: Path) -> None:
    migrated = connection.exec_driver_sql(
        "SELECT 1 FROM schema_migrations WHERE version = ?",
        (DEEP_RESEARCH_CUTOVER,),
    ).first()
    if migrated:
        return

    tables = set(inspect(connection).get_table_names())
    run_columns = (
        {column["name"] for column in inspect(connection).get_columns("conversation_runs")}
        if "conversation_runs" in tables
        else set()
    )
    if "mode" in run_columns:
        _delete_research_runs(connection, artifact_dir, tables)

    obsolete_columns = {
        "messages": ("report_summary",),
        "conversation_runs": (
            "mode",
            "max_parallel_agents",
            "global_review_json",
            "has_evidence_gaps",
            "report_summary",
        ),
        "tool_executions": ("step_id",),
        "run_events": ("step_id",),
    }
    _drop_obsolete_indexes(connection, tables, obsolete_columns)
    for table, names in obsolete_columns.items():
        if table not in tables:
            continue
        columns = {column["name"] for column in inspect(connection).get_columns(table)}
        for name in names:
            if name in columns:
                connection.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN {name}")

    connection.exec_driver_sql("DROP TABLE IF EXISTS research_steps")
    connection.exec_driver_sql(
        "INSERT INTO schema_migrations (version) VALUES (?)",
        (DEEP_RESEARCH_CUTOVER,),
    )


def _drop_obsolete_indexes(
    connection: Connection,
    tables: set[str],
    obsolete_columns: dict[str, tuple[str, ...]],
) -> None:
    quote = connection.dialect.identifier_preparer.quote
    inspector = inspect(connection)
    for table, columns in obsolete_columns.items():
        if table not in tables:
            continue
        for index in inspector.get_indexes(table):
            if set(index["column_names"]) & set(columns):
                connection.exec_driver_sql(f"DROP INDEX {quote(index['name'])}")


def _delete_research_runs(
    connection: Connection,
    artifact_dir: Path,
    tables: set[str],
) -> None:
    run_ids = [
        row[0]
        for row in connection.exec_driver_sql(
            "SELECT id FROM conversation_runs WHERE mode = 'deep_research'"
        )
    ]
    if not run_ids:
        return

    artifact_root = (artifact_dir / "runs").resolve()
    for run_id in run_ids:
        run_artifact = (artifact_root / run_id).resolve()
        if run_artifact.parent != artifact_root:
            raise RuntimeError("Deep Research 产物路径无效")
        if run_artifact.exists():
            shutil.rmtree(run_artifact)

    connection.exec_driver_sql(
        "CREATE TEMP TABLE removed_deep_messages AS "
        "SELECT user_message_id AS id FROM conversation_runs "
        "WHERE mode = 'deep_research' UNION SELECT assistant_message_id "
        "FROM conversation_runs WHERE mode = 'deep_research'"
    )
    connection.exec_driver_sql(
        "UPDATE conversation_runs SET retry_of_run_id = NULL WHERE retry_of_run_id IN "
        "(SELECT id FROM conversation_runs WHERE mode = 'deep_research')"
    )
    dependent_deletes = {
        "run_events": "DELETE FROM run_events WHERE run_id IN ",
        "workspace_patches": "DELETE FROM workspace_patches WHERE run_id IN ",
        "tool_approvals": "DELETE FROM tool_approvals WHERE run_id IN ",
        "tool_executions": "DELETE FROM tool_executions WHERE run_id IN ",
        "research_steps": "DELETE FROM research_steps WHERE run_id IN ",
    }
    for table, statement in dependent_deletes.items():
        if table in tables:
            connection.exec_driver_sql(
                statement + "(SELECT id FROM conversation_runs WHERE mode = 'deep_research')"
            )
    connection.exec_driver_sql("DELETE FROM conversation_runs WHERE mode = 'deep_research'")
    connection.exec_driver_sql(
        "DELETE FROM messages WHERE id IN (SELECT id FROM removed_deep_messages)"
    )
    connection.exec_driver_sql("DROP TABLE removed_deep_messages")
