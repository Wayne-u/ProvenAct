from __future__ import annotations

import json
import uuid

from sqlalchemy import inspect

from ..features.chat.context.state import EMPTY_CONTEXT_STATE

MIGRATION = "20260718_context_generations_v1"


def _id() -> str:
    return str(uuid.uuid4())


def migrate_context_generations(connection) -> None:
    tables = set(inspect(connection).get_table_names())
    if not {"conversations", "messages", "conversation_branches", "context_generations"} <= tables:
        return
    migrated = connection.exec_driver_sql(
        "SELECT 1 FROM schema_migrations WHERE version = ?", (MIGRATION,)
    ).first()
    if migrated:
        return

    conversation_columns = {
        column["name"] for column in inspect(connection).get_columns("conversations")
    }
    additions = {
        "current_generation_id": "VARCHAR(36)",
        "current_branch_id": "VARCHAR(36)",
        "active_head_run_id": "VARCHAR(36)",
        "context_revision": "INTEGER NOT NULL DEFAULT 0",
        "next_message_seq": "INTEGER NOT NULL DEFAULT 1",
        "forked_from_conversation_id": "VARCHAR(36)",
        "forked_from_checkpoint_id": "VARCHAR(36)",
    }
    for name, definition in additions.items():
        if name not in conversation_columns:
            connection.exec_driver_sql(f"ALTER TABLE conversations ADD COLUMN {name} {definition}")

    message_columns = {column["name"] for column in inspect(connection).get_columns("messages")}
    if "branch_id" not in message_columns:
        connection.exec_driver_sql("ALTER TABLE messages ADD COLUMN branch_id VARCHAR(36)")
    if "seq" not in message_columns:
        connection.exec_driver_sql("ALTER TABLE messages ADD COLUMN seq INTEGER")

    if "conversation_runs" in tables:
        run_columns = {
            column["name"] for column in inspect(connection).get_columns("conversation_runs")
        }
        if "branch_id" not in run_columns:
            connection.exec_driver_sql(
                "ALTER TABLE conversation_runs ADD COLUMN branch_id VARCHAR(36)"
            )
        if "generation_id" not in run_columns:
            connection.exec_driver_sql(
                "ALTER TABLE conversation_runs ADD COLUMN generation_id VARCHAR(36)"
            )

    conversations = connection.exec_driver_sql(
        "SELECT id FROM conversations ORDER BY created_at, id"
    ).mappings()
    for conversation in conversations:
        conversation_id = conversation["id"]
        branch_id = _id()
        generation_id = _id()
        messages = list(
            connection.exec_driver_sql(
                "SELECT id FROM messages WHERE conversation_id = ? ORDER BY created_at, id",
                (conversation_id,),
            ).mappings()
        )
        connection.exec_driver_sql(
            "INSERT INTO conversation_branches "
            "(id, conversation_id, parent_branch_id, forked_from_checkpoint_id, "
            "head_run_id, current_generation_id, label, created_at) "
            "VALUES (?, ?, NULL, NULL, NULL, ?, 'main', CURRENT_TIMESTAMP)",
            (branch_id, conversation_id, generation_id),
        )
        connection.exec_driver_sql(
            "INSERT INTO context_generations "
            "(id, conversation_id, branch_id, generation, parent_generation_id, "
            "source_run_id, source_group_seq, reason, "
            "created_seq, compacted_through_seq, current_state_json, rollup_json, "
            "active_fact_ids_json, segment_ids_json, anchor_message_ids_json, "
            "raw_tail_message_ids_json, history_projection_json, stable_prefix_hash, "
            "rules_hash, tool_schema_hash, "
            "model_profile_id, before_tokens, after_tokens, trigger_tokens, target_tokens, "
            "target_ratio, actual_ratio, "
            "protected_floor, created_at) "
            "VALUES (?, ?, ?, 1, NULL, NULL, 0, 'initial', 0, NULL, ?, '[]', '[]', "
            "'[]', '[]', ?, '{\"version\":1,\"turns\":[]}', '', '', '', NULL, "
            "0, 0, 0, 0, 35, 0, 4, "
            "CURRENT_TIMESTAMP)",
            (
                generation_id,
                conversation_id,
                branch_id,
                EMPTY_CONTEXT_STATE,
                json.dumps([message["id"] for message in messages]),
            ),
        )
        for seq, message in enumerate(messages, 1):
            connection.exec_driver_sql(
                "UPDATE messages SET branch_id = ?, seq = ? WHERE id = ?",
                (branch_id, seq, message["id"]),
            )
        if "conversation_runs" in tables:
            connection.exec_driver_sql(
                "UPDATE conversation_runs SET branch_id = ?, generation_id = ? "
                "WHERE conversation_id = ?",
                (branch_id, generation_id, conversation_id),
            )
        connection.exec_driver_sql(
            "UPDATE conversations SET current_branch_id = ?, current_generation_id = ?, "
            "next_message_seq = ?, context_revision = 1 WHERE id = ?",
            (branch_id, generation_id, len(messages) + 1, conversation_id),
        )

    connection.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_message_conversation_seq "
        "ON messages (conversation_id, seq)"
    )
    for name in ("memory_json", "memory_until_message_id", "memory_revision"):
        columns = {column["name"] for column in inspect(connection).get_columns("conversations")}
        if name in columns:
            connection.exec_driver_sql(f"ALTER TABLE conversations DROP COLUMN {name}")
    connection.exec_driver_sql("INSERT INTO schema_migrations (version) VALUES (?)", (MIGRATION,))
