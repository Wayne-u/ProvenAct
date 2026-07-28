from __future__ import annotations

from sqlalchemy import inspect

from .cutovers import cancel_runs


MIGRATION_ID = "20260728_tool_protocol_v3"
WORKSPACE_RECEIPT_MIGRATION_ID = "20260728_workspace_patch_receipts_v1"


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


def migrate_workspace_patch_receipts(connection) -> None:
    migrated = connection.exec_driver_sql(
        "SELECT 1 FROM schema_migrations WHERE version = ?",
        (WORKSPACE_RECEIPT_MIGRATION_ID,),
    ).first()
    if migrated:
        return
    inspector = inspect(connection)
    if "workspace_patches" in inspector.get_table_names():
        columns = {
            column["name"]: column
            for column in inspector.get_columns("workspace_patches")
        }
        if not columns["before_tree_id"]["nullable"]:
            connection.exec_driver_sql(
                "ALTER TABLE workspace_patches RENAME TO workspace_patches_old"
            )
            connection.exec_driver_sql("DROP INDEX IF EXISTS ix_workspace_patches_run_id")
            connection.exec_driver_sql(
                "DROP INDEX IF EXISTS ix_workspace_patches_tool_execution_id"
            )
            connection.exec_driver_sql(
                """
                CREATE TABLE workspace_patches (
                    id VARCHAR(36) NOT NULL PRIMARY KEY,
                    run_id VARCHAR(36) NOT NULL,
                    tool_execution_id VARCHAR(36) NOT NULL,
                    path TEXT NOT NULL,
                    change_type VARCHAR(24) NOT NULL,
                    content_kind VARCHAR(24) NOT NULL,
                    before_sha256 VARCHAR(64) NOT NULL,
                    after_sha256 VARCHAR(64) NOT NULL,
                    before_blob_id VARCHAR(40) NOT NULL,
                    after_blob_id VARCHAR(40) NOT NULL,
                    before_tree_id VARCHAR(40),
                    after_tree_id VARCHAR(40),
                    before_size INTEGER,
                    after_size INTEGER,
                    before_mtime_ns INTEGER,
                    after_mtime_ns INTEGER,
                    before_mode INTEGER,
                    after_mode INTEGER,
                    created_at DATETIME NOT NULL,
                    CONSTRAINT uq_workspace_patch_tool_path
                        UNIQUE (tool_execution_id, path),
                    FOREIGN KEY(run_id) REFERENCES conversation_runs (id),
                    FOREIGN KEY(tool_execution_id) REFERENCES tool_executions (id)
                        ON DELETE CASCADE
                )
                """
            )
            column_names = ", ".join(columns)
            connection.exec_driver_sql(
                f"INSERT INTO workspace_patches ({column_names}) "
                f"SELECT {column_names} FROM workspace_patches_old"
            )
            connection.exec_driver_sql("DROP TABLE workspace_patches_old")
            connection.exec_driver_sql(
                "CREATE INDEX ix_workspace_patches_run_id "
                "ON workspace_patches (run_id)"
            )
            connection.exec_driver_sql(
                "CREATE INDEX ix_workspace_patches_tool_execution_id "
                "ON workspace_patches (tool_execution_id)"
            )
    connection.exec_driver_sql(
        "INSERT INTO schema_migrations (version) VALUES (?)",
        (WORKSPACE_RECEIPT_MIGRATION_ID,),
    )
