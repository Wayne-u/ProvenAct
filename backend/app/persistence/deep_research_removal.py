import shutil
from pathlib import Path

from sqlalchemy import inspect
from sqlalchemy.engine import Connection


DEEP_RESEARCH_CUTOVER = "20260718_remove_deep_research_v1"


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
