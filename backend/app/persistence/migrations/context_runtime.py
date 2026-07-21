from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import inspect

from ...ingestion.chunking import token_count


MIGRATION_ID = "20260721_context_runtime_v1"
CHECKPOINT_DIGEST_MIGRATION_ID = "20260721_checkpoint_digest_v2"
TOOL_ARGUMENTS_MIGRATION_ID = "20260721_tool_arguments_v1"
ACTIVE_STATUSES = ("queued", "running", "canceling", "awaiting_approval")
TERMINAL_STATUSES = ("succeeded", "failed", "canceled")


def _json_object(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _canonical(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _migrated_handoff(connection, run: dict[str, Any]) -> tuple[str, int, int]:
    user = connection.exec_driver_sql(
        "SELECT content FROM messages WHERE id = ?", (run["user_message_id"],)
    ).scalar_one_or_none()
    executions = list(
        connection.exec_driver_sql(
            "SELECT id, tool_name, result_json, status, error FROM tool_executions "
            "WHERE run_id = ? ORDER BY created_at, id",
            (run["id"],),
        ).mappings()
    )
    changed_files = list(
        connection.exec_driver_sql(
            "SELECT DISTINCT path FROM workspace_patches WHERE run_id = ? ORDER BY path",
            (run["id"],),
        ).scalars()
    )
    completed: list[str] = []
    verification: list[str] = []
    errors: list[str] = []
    artifacts: list[str] = []
    for execution in executions:
        result = _json_object(execution["result_json"])
        summary = str(result.get("summary") or "").strip()
        if summary and execution["status"] == "completed":
            completed.append(summary)
            if execution["tool_name"] == "shell":
                verification.append(summary)
        if execution["error"]:
            errors.append(str(execution["error"]))
        if result.get("artifact_path"):
            artifacts.append(str(execution["id"]))
    handoff = {
        "version": 1,
        "current_objective": str(user or ""),
        "constraints": [],
        "decisions": [],
        "completed": completed,
        "changed_files": changed_files,
        "verification": verification,
        "errors_and_corrections": errors,
        "open_issues": [],
        "next_actions": [],
        "artifact_execution_ids": artifacts,
        "source_group_seq": len(executions),
    }
    serialized = _canonical(handoff)
    return serialized, token_count(serialized), len(executions)


def _cancel_active_runs(connection) -> None:
    reason = "运行使用旧版上下文状态，已在上下文系统切换时取消"
    placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
    rows = list(
        connection.exec_driver_sql(
            f"SELECT id, assistant_message_id FROM conversation_runs "
            f"WHERE status IN ({placeholders})",
            ACTIVE_STATUSES,
        ).mappings()
    )
    for run in rows:
        connection.exec_driver_sql(
            "UPDATE conversation_runs SET status = 'canceled', stage = 'canceled', "
            "current_activity = ?, error = ?, tool_checkpoint_json = '{}', "
            "finished_at = CURRENT_TIMESTAMP WHERE id = ?",
            (reason, reason, run["id"]),
        )
        connection.exec_driver_sql(
            "UPDATE messages SET status = 'canceled', error = ? WHERE id = ?",
            (reason, run["assistant_message_id"]),
        )
        connection.exec_driver_sql(
            "UPDATE tool_approvals SET status = 'canceled', decision = 'cutover', "
            "decided_at = CURRENT_TIMESTAMP WHERE run_id = ? AND status = 'pending'",
            (run["id"],),
        )
        connection.exec_driver_sql(
            "UPDATE tool_executions SET status = 'error', error = ? "
            "WHERE run_id = ? AND status IN ('planned', 'queued', 'running')",
            (reason, run["id"]),
        )


def _materialize_completed_runs(connection) -> None:
    placeholders = ",".join("?" for _ in TERMINAL_STATUSES)
    runs = list(
        connection.exec_driver_sql(
            f"SELECT id, user_message_id FROM conversation_runs WHERE status IN ({placeholders})",
            TERMINAL_STATUSES,
        ).mappings()
    )
    for run in runs:
        handoff, handoff_tokens, group_seq = _migrated_handoff(connection, run)
        connection.exec_driver_sql(
            "UPDATE conversation_runs SET context_tail_json = ?, "
            "context_tail_tokens = 0, context_handoff_json = ?, "
            "context_handoff_tokens = ?, context_handoff_group_seq = ? WHERE id = ?",
            (
                '{"version":1,"groups":[]}',
                handoff,
                handoff_tokens,
                group_seq,
                run["id"],
            ),
        )


def _materialize_checkpoint_digests(connection) -> None:
    rows = list(
        connection.exec_driver_sql(
            "SELECT checkpoints.id, checkpoints.generation_id, checkpoints.message_seq, "
            "runs.context_tail_json, runs.context_handoff_json, "
            "generations.generation, generations.compacted_through_seq, "
            "generations.current_state_json, generations.rollup_json, "
            "generations.active_fact_ids_json, generations.segment_ids_json, "
            "generations.anchor_message_ids_json, "
            "generations.raw_tail_message_ids_json, generations.history_projection_json "
            "FROM run_checkpoints AS checkpoints "
            "JOIN conversation_runs AS runs ON runs.id = checkpoints.run_id "
            "JOIN context_generations AS generations "
            "ON generations.id = checkpoints.generation_id"
        ).mappings()
    )
    for row in rows:
        payload = _canonical(
            {
                "generation_id": row["generation_id"],
                "message_seq": row["message_seq"],
                "generation_context": {
                    "generation": row["generation"],
                    "compacted_through_seq": row["compacted_through_seq"],
                    "current_state": json.loads(row["current_state_json"]),
                    "rollup": json.loads(row["rollup_json"]),
                    "active_fact_ids": json.loads(row["active_fact_ids_json"]),
                    "segment_ids": json.loads(row["segment_ids_json"]),
                    "anchor_message_ids": json.loads(row["anchor_message_ids_json"]),
                    "raw_tail_message_ids": json.loads(row["raw_tail_message_ids_json"]),
                    "history_projection": json.loads(row["history_projection_json"]),
                },
                "tail": json.loads(row["context_tail_json"]),
                "handoff": json.loads(row["context_handoff_json"]),
            }
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        connection.exec_driver_sql(
            "UPDATE run_checkpoints SET context_digest = ? WHERE id = ?",
            (digest, row["id"]),
        )


def migrate_context_runtime(connection) -> None:
    migrated = connection.exec_driver_sql(
        "SELECT 1 FROM schema_migrations WHERE version = ?", (MIGRATION_ID,)
    ).first()
    if migrated or "conversation_runs" not in inspect(connection).get_table_names():
        return
    _cancel_active_runs(connection)
    _materialize_completed_runs(connection)
    _materialize_checkpoint_digests(connection)
    columns = {column["name"] for column in inspect(connection).get_columns("conversation_runs")}
    if "tool_current_tokens" in columns:
        connection.exec_driver_sql("ALTER TABLE conversation_runs DROP COLUMN tool_current_tokens")
    connection.exec_driver_sql(
        "INSERT INTO schema_migrations (version) VALUES (?)", (MIGRATION_ID,)
    )


def migrate_checkpoint_digests(connection) -> None:
    migrated = connection.exec_driver_sql(
        "SELECT 1 FROM schema_migrations WHERE version = ?",
        (CHECKPOINT_DIGEST_MIGRATION_ID,),
    ).first()
    tables = inspect(connection).get_table_names()
    if migrated or "run_checkpoints" not in tables:
        return
    _materialize_checkpoint_digests(connection)
    connection.exec_driver_sql(
        "INSERT INTO schema_migrations (version) VALUES (?)",
        (CHECKPOINT_DIGEST_MIGRATION_ID,),
    )


def migrate_tool_arguments(connection) -> None:
    migrated = connection.exec_driver_sql(
        "SELECT 1 FROM schema_migrations WHERE version = ?",
        (TOOL_ARGUMENTS_MIGRATION_ID,),
    ).first()
    tables = inspect(connection).get_table_names()
    if migrated or "tool_executions" not in tables:
        return
    rows = connection.exec_driver_sql("SELECT id, arguments_json FROM tool_executions").mappings()
    for row in rows:
        value = json.loads(row["arguments_json"])
        if isinstance(value, dict) and value.get("version") == 1:
            continue
        if value == {}:
            value = []
        if not isinstance(value, list) or any(
            not isinstance(item, dict)
            or set(item) != {"label", "value"}
            or not isinstance(item["label"], str)
            or not isinstance(item["value"], (str, list))
            or (
                isinstance(item["value"], list)
                and any(not isinstance(part, str) for part in item["value"])
            )
            for item in value
        ):
            raise RuntimeError("旧 ToolExecution 参数审计格式无效")
        migrated_value = {
            "version": 1,
            "arguments": {},
            "display": value,
        }
        connection.exec_driver_sql(
            "UPDATE tool_executions SET arguments_json = ? WHERE id = ?",
            (_canonical(migrated_value), row["id"]),
        )
    connection.exec_driver_sql(
        "INSERT INTO schema_migrations (version) VALUES (?)",
        (TOOL_ARGUMENTS_MIGRATION_ID,),
    )
