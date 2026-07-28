from __future__ import annotations

from .cutovers import cancel_runs


MIGRATION_ID = "20260728_tool_protocol_v3"


def migrate_tool_protocol_v3(connection) -> None:
    migrated = connection.exec_driver_sql(
        "SELECT 1 FROM schema_migrations WHERE version = ?",
        (MIGRATION_ID,),
    ).first()
    if migrated:
        return
    rows = list(
        connection.exec_driver_sql(
            "SELECT id, assistant_message_id FROM conversation_runs "
            "WHERE status IN ('queued', 'running', 'canceling', 'awaiting_approval') "
            "AND tool_protocol_version < 3"
        ).mappings()
    )
    cancel_runs(
        connection,
        rows,
        "运行使用旧版工具协议，已取消；请重新发送任务",
    )
    connection.exec_driver_sql(
        "INSERT INTO schema_migrations (version) VALUES (?)",
        (MIGRATION_ID,),
    )
