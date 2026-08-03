from __future__ import annotations

import json

from sqlalchemy import inspect

from .cutovers import cancel_runs


MIGRATION_ID = "20260728_tool_protocol_v4"
WORKSPACE_RECEIPT_MIGRATION_ID = "20260728_workspace_patch_receipts_v1"
WAITING_TASK_INDEX_MIGRATION_ID = "20260729_active_run_includes_waiting_task"
CHECKPOINT_V5_MIGRATION_ID = "20260729_tool_checkpoint_v5"
TASK_NOTIFICATION_MIGRATION_ID = "20260803_runtime_task_notifications_v1"


def migrate_tool_protocol_v4(connection) -> None:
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
            "AND tool_protocol_version < 4"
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


def migrate_waiting_task_index(connection) -> None:
    migrated = connection.exec_driver_sql(
        "SELECT 1 FROM schema_migrations WHERE version = ?",
        (WAITING_TASK_INDEX_MIGRATION_ID,),
    ).first()
    if migrated:
        return
    if "conversation_runs" in inspect(connection).get_table_names():
        connection.exec_driver_sql("DROP INDEX IF EXISTS uq_active_conversation_run")
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX uq_active_conversation_run ON conversation_runs "
            "(conversation_id) WHERE status IN "
            "('queued', 'running', 'canceling', 'awaiting_approval', 'waiting_task')"
        )
    connection.exec_driver_sql(
        "INSERT INTO schema_migrations (version) VALUES (?)",
        (WAITING_TASK_INDEX_MIGRATION_ID,),
    )


def migrate_runtime_task_notifications(connection) -> None:
    migrated = connection.exec_driver_sql(
        "SELECT 1 FROM schema_migrations WHERE version = ?",
        (TASK_NOTIFICATION_MIGRATION_ID,),
    ).first()
    if migrated:
        return
    if "runtime_tasks" in inspect(connection).get_table_names():
        connection.exec_driver_sql(
            "UPDATE runtime_tasks SET notification_consumed_at = "
            "COALESCE(finished_at, created_at, CURRENT_TIMESTAMP) "
            "WHERE status IN ('succeeded', 'failed', 'canceled', 'interrupted') "
            "AND notification_consumed_at IS NULL"
        )
    connection.exec_driver_sql(
        "INSERT INTO schema_migrations (version) VALUES (?)",
        (TASK_NOTIFICATION_MIGRATION_ID,),
    )


def migrate_tool_checkpoints_v5(connection) -> None:
    migrated = connection.exec_driver_sql(
        "SELECT 1 FROM schema_migrations WHERE version = ?",
        (CHECKPOINT_V5_MIGRATION_ID,),
    ).first()
    if migrated:
        return
    if "conversation_runs" in inspect(connection).get_table_names():
        rows = connection.exec_driver_sql(
            "SELECT id, tool_checkpoint_json FROM conversation_runs "
            "WHERE tool_checkpoint_json != '{}'"
        ).mappings()
        for row in rows:
            checkpoint = json.loads(row["tool_checkpoint_json"])
            if checkpoint.get("version") != 4 or not isinstance(
                checkpoint.get("state"), dict
            ):
                raise RuntimeError(
                    f"Run {row['id']} 包含无法迁移的工具检查点"
                )
            state = checkpoint["state"]
            state.pop("guard_reviews", None)
            state.pop("prior_epoch_read_notice_epoch", None)
            checkpoint["version"] = 5
            connection.exec_driver_sql(
                "UPDATE conversation_runs SET tool_checkpoint_json = ? WHERE id = ?",
                (
                    json.dumps(
                        checkpoint,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    row["id"],
                ),
            )
    connection.exec_driver_sql(
        "INSERT INTO schema_migrations (version) VALUES (?)",
        (CHECKPOINT_V5_MIGRATION_ID,),
    )
