from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import inspect

from ...ingestion.chunking import token_count


MIGRATION_ID = "20260721_context_runtime_v1"
L3_ONLY_MIGRATION_ID = "20260727_l3_only_context_v1"
CHECKPOINT_DIGEST_MIGRATION_ID = "20260721_checkpoint_digest_v2"
TOOL_ARGUMENTS_MIGRATION_ID = "20260721_tool_arguments_v1"
ACTIVE_STATUSES = ("queued", "running", "canceling", "awaiting_approval")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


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


def _raw_tail(raw: str) -> tuple[str, int]:
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        value = {}
    groups = []
    messages = []
    for source in value.get("groups", []) if isinstance(value, dict) else []:
        if not isinstance(source, dict) or source.get("state", "raw") != "raw":
            continue
        group = dict(source)
        group.pop("state", None)
        groups.append(group)
        messages.extend(
            [
                group.get("assistant", {}),
                *(group.get("results") or []),
                *(group.get("internal_messages") or []),
            ]
        )
    serialized_messages = json.dumps(
        messages,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return _canonical({"version": 1, "groups": groups}), token_count(serialized_messages)


def _checkpoint_payload(row: dict[str, Any]) -> dict[str, Any]:
    return {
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
    }


def _materialize_checkpoint_digests(connection) -> None:
    rows = connection.exec_driver_sql(
        "SELECT checkpoints.id, checkpoints.generation_id, checkpoints.message_seq, "
        "runs.context_tail_json, generations.generation, "
        "generations.compacted_through_seq, generations.current_state_json, "
        "generations.rollup_json, generations.active_fact_ids_json, "
        "generations.segment_ids_json, generations.anchor_message_ids_json, "
        "generations.raw_tail_message_ids_json, generations.history_projection_json "
        "FROM run_checkpoints AS checkpoints "
        "JOIN conversation_runs AS runs ON runs.id = checkpoints.run_id "
        "JOIN context_generations AS generations "
        "ON generations.id = checkpoints.generation_id"
    ).mappings()
    for row in rows:
        digest = hashlib.sha256(_canonical(_checkpoint_payload(row)).encode("utf-8")).hexdigest()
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
    connection.exec_driver_sql(
        "UPDATE conversation_runs SET context_tail_json = "
        "'{\"version\":1,\"groups\":[]}', context_tail_tokens = 0"
    )
    connection.exec_driver_sql(
        "INSERT INTO schema_migrations (version) VALUES (?)", (MIGRATION_ID,)
    )


def migrate_l3_context_runtime(connection) -> None:
    migrated = connection.exec_driver_sql(
        "SELECT 1 FROM schema_migrations WHERE version = ?", (L3_ONLY_MIGRATION_ID,)
    ).first()
    if migrated or "conversation_runs" not in inspect(connection).get_table_names():
        return
    _cancel_active_runs(connection)
    rows = connection.exec_driver_sql(
        "SELECT id, context_tail_json FROM conversation_runs"
    ).mappings()
    for row in rows:
        tail_json, tail_tokens = _raw_tail(row["context_tail_json"])
        connection.exec_driver_sql(
            "UPDATE conversation_runs SET context_tail_json = ?, "
            "context_tail_tokens = ? WHERE id = ?",
            (tail_json, tail_tokens, row["id"]),
        )
    _materialize_checkpoint_digests(connection)
    connection.exec_driver_sql(
        "INSERT INTO schema_migrations (version) VALUES (?)",
        (L3_ONLY_MIGRATION_ID,),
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
