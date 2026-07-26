import json
import shutil
import sqlite3
from pathlib import Path

from sqlalchemy import inspect

from ...core.config import CHAT_MAX_OUTPUT_TOKENS, get_settings
from ..context_generation_migration import migrate_context_generations
from ..database import Base, engine
from ..deep_research_removal import rebuild_research_step_tables, remove_deep_research
from .context_runtime import (
    migrate_checkpoint_digests,
    migrate_context_runtime,
    migrate_tool_arguments,
)

SHELL_TOOL_CUTOVER = "20260716_shell_tool_cutover_v1"
SHELL_PREFLIGHT_CUTOVER = "20260717_shell_preflight_v2"
SKILL_SNAPSHOT_CUTOVER = "20260725_skill_snapshot_v2"
GLOBAL_CHAT_OUTPUT_BUDGET = "20260726_global_chat_output_budget_v2"
OBSOLETE_EXECUTION_TOOLS = {"run_python", "run_tests", "execute_command"}

settings = get_settings()


def _sqlite_database_path() -> Path:
    if engine.url.get_backend_name() != "sqlite":
        raise RuntimeError("当前数据库迁移仅支持 SQLite")
    database = engine.url.database
    if not database or database == ":memory:":
        raise RuntimeError("内存 SQLite 不支持表重建迁移")
    return Path(database).resolve()


def _make_knowledge_base_embedding_nullable() -> None:
    inspector = inspect(engine)
    if "knowledge_bases" not in inspector.get_table_names():
        return
    embedding_column = next(
        column
        for column in inspector.get_columns("knowledge_bases")
        if column["name"] == "embedding_profile_id"
    )
    if embedding_column["nullable"]:
        return

    engine.dispose()
    database_path = _sqlite_database_path()
    with sqlite3.connect(database_path) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.executescript(
            """
            BEGIN;
            DROP TABLE IF EXISTS knowledge_bases_new;
            CREATE TABLE knowledge_bases_new (
                id VARCHAR(36) NOT NULL PRIMARY KEY,
                name VARCHAR(160) NOT NULL UNIQUE,
                description TEXT NOT NULL,
                embedding_profile_id VARCHAR(36),
                evidence_threshold FLOAT NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                FOREIGN KEY(embedding_profile_id) REFERENCES model_profiles (id)
            );
            INSERT INTO knowledge_bases_new (
                id, name, description, embedding_profile_id, evidence_threshold,
                created_at, updated_at
            )
            SELECT id, name, description, embedding_profile_id, evidence_threshold,
                   created_at, updated_at
            FROM knowledge_bases;
            DROP TABLE knowledge_bases;
            ALTER TABLE knowledge_bases_new RENAME TO knowledge_bases;
            COMMIT;
            """
        )
        connection.execute("PRAGMA foreign_keys = ON")
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(f"知识库表迁移后外键校验失败: {violations[:3]}")


def _reset_chat_tables(connection) -> None:
    from ...features.chat.context.models import (
        ContextArtifact,
        ContextFact,
        ContextGeneration,
        ContextSegment,
        ConversationBranch,
        ModelCallUsage,
        RunCheckpoint,
    )
    from ...features.chat.runs.models import (
        ConversationPermissionGrant,
        ConversationRun,
        RunEvent,
        ToolApproval,
        ToolExecution,
        WorkspacePatch,
    )
    from ..models import Conversation, Message

    connection.exec_driver_sql("DELETE FROM ingestion_jobs WHERE job_type = 'chat'")
    tables = (
        Conversation.__table__,
        ConversationBranch.__table__,
        ContextGeneration.__table__,
        ContextSegment.__table__,
        ContextFact.__table__,
        ContextArtifact.__table__,
        ConversationPermissionGrant.__table__,
        Message.__table__,
        ConversationRun.__table__,
        RunCheckpoint.__table__,
        ModelCallUsage.__table__,
        ToolExecution.__table__,
        WorkspacePatch.__table__,
        RunEvent.__table__,
        ToolApproval.__table__,
    )
    for table in reversed(tables):
        table.drop(connection, checkfirst=True)
    for table in tables:
        table.create(connection)


def _checkpoint_uses_obsolete_execution_tool(raw: str) -> bool:
    try:
        checkpoint = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return False
    if not isinstance(checkpoint, dict):
        return False
    names = {name for name in checkpoint.get("tool_names") or [] if isinstance(name, str)}
    state = checkpoint.get("state") or {}
    if not isinstance(state, dict):
        return bool(names.intersection(OBSOLETE_EXECUTION_TOOLS))
    for call in state.get("pending_calls") or []:
        function = call.get("function") if isinstance(call, dict) else {}
        if isinstance(function, dict):
            names.add(function.get("name"))
    return bool(names.intersection(OBSOLETE_EXECUTION_TOOLS))


def _cancel_obsolete_execution_checkpoints(connection) -> int:
    rows = connection.exec_driver_sql(
        "SELECT id, assistant_message_id, tool_checkpoint_json "
        "FROM conversation_runs WHERE status IN "
        "('queued', 'running', 'canceling', 'awaiting_approval')"
    ).mappings()
    obsolete = [
        row for row in rows if _checkpoint_uses_obsolete_execution_tool(row["tool_checkpoint_json"])
    ]
    _cancel_cutover_runs(
        connection,
        obsolete,
        "运行使用已移除的旧执行工具，请重新发送任务",
    )
    return len(obsolete)


def _cancel_cutover_runs(connection, rows, reason: str) -> None:
    for row in rows:
        connection.exec_driver_sql(
            "UPDATE conversation_runs SET status = 'canceled', stage = 'canceled', "
            "current_activity = ?, error = ?, tool_checkpoint_json = '{}', "
            "finished_at = CURRENT_TIMESTAMP WHERE id = ?",
            (reason, reason, row["id"]),
        )
        connection.exec_driver_sql(
            "UPDATE messages SET status = 'canceled', error = ? WHERE id = ?",
            (reason, row["assistant_message_id"]),
        )
        connection.exec_driver_sql(
            "UPDATE tool_approvals SET status = 'canceled', decision = 'cutover', "
            "decided_at = CURRENT_TIMESTAMP WHERE run_id = ? AND status = 'pending'",
            (row["id"],),
        )
        connection.exec_driver_sql(
            "UPDATE tool_executions SET status = 'error', error = ? "
            "WHERE run_id = ? AND status IN ('planned', 'queued', 'running')",
            (reason, row["id"]),
        )


def _checkpoint_schema_version(raw: str) -> int | None:
    try:
        checkpoint = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return 0
    if not checkpoint:
        return None
    return checkpoint.get("version") if isinstance(checkpoint, dict) else 0


def _cutover_shell_preflight_v2(connection) -> int:
    rows = connection.exec_driver_sql(
        "SELECT id, assistant_message_id, tool_checkpoint_json "
        "FROM conversation_runs WHERE status IN "
        "('queued', 'running', 'canceling', 'awaiting_approval')"
    ).mappings()
    obsolete = [
        row
        for row in rows
        if _checkpoint_schema_version(row["tool_checkpoint_json"]) not in {None, 2}
    ]
    _cancel_cutover_runs(
        connection,
        obsolete,
        "运行使用旧版审批检查点，已取消；请重新发送任务",
    )
    connection.exec_driver_sql(
        "UPDATE tool_executions SET status = 'completed' WHERE status = 'succeeded'"
    )
    connection.exec_driver_sql(
        "UPDATE tool_executions SET status = 'error' WHERE status = 'failed'"
    )
    connection.exec_driver_sql("DELETE FROM conversation_permission_grants")
    return len(obsolete)


def migrate_database() -> None:
    _make_knowledge_base_embedding_nullable()
    inspector = inspect(engine)
    reset_run_artifacts = False
    table_additions = {
        "model_profiles": {
            "context_window": "INTEGER",
            "max_output_tokens": "INTEGER",
            "is_enabled": "BOOLEAN NOT NULL DEFAULT 1",
        },
        "documents": {
            "primary_folder_id": "VARCHAR(36)",
            "import_source_id": "VARCHAR(36)",
            "source_relative_path": "TEXT",
            "deleted_at": "DATETIME",
            "purge_after": "DATETIME",
        },
        "document_folders": {
            "deleted_at": "DATETIME",
            "purge_after": "DATETIME",
        },
        "evaluation_cases": {
            "answerable": "BOOLEAN NOT NULL DEFAULT 1",
            "expected_document_ids_json": "TEXT NOT NULL DEFAULT '[]'",
            "expected_evidence_texts_json": "TEXT NOT NULL DEFAULT '[]'",
            "retrieval_folder_ids_json": "TEXT NOT NULL DEFAULT '[]'",
            "tags_json": "TEXT NOT NULL DEFAULT '[]'",
            "notes": "TEXT NOT NULL DEFAULT ''",
            "status": "VARCHAR(24) NOT NULL DEFAULT 'draft'",
        },
        "conversations": {
            "archived_at": "DATETIME",
            "permission_mode": "VARCHAR(24) NOT NULL DEFAULT 'auto'",
        },
        "conversation_runs": {
            "generation_id": "VARCHAR(36)",
            "initial_generation_id": "VARCHAR(36)",
            "context_epoch": "INTEGER NOT NULL DEFAULT 0",
            "context_used_tokens": "INTEGER NOT NULL DEFAULT 0",
            "cached_input_tokens": "INTEGER NOT NULL DEFAULT 0",
            "model_calls": "INTEGER NOT NULL DEFAULT 0",
            "peak_input_tokens": "INTEGER NOT NULL DEFAULT 0",
            "context_tail_json": ('TEXT NOT NULL DEFAULT \'{"version":1,"groups":[]}\''),
            "context_tail_tokens": "INTEGER NOT NULL DEFAULT 0",
            "context_handoff_json": (
                'TEXT NOT NULL DEFAULT \'{"version":1,"current_objective":"",'
                '"constraints":[],"decisions":[],"completed":[],'
                '"changed_files":[],"verification":[],'
                '"errors_and_corrections":[],"open_issues":[],'
                '"next_actions":[],"artifact_execution_ids":[],'
                '"source_group_seq":0}\''
            ),
            "context_handoff_tokens": "INTEGER NOT NULL DEFAULT 0",
            "context_handoff_group_seq": "INTEGER NOT NULL DEFAULT 0",
            "workspace_root": "TEXT",
            "tool_checkpoint_json": "TEXT NOT NULL DEFAULT '{}'",
            "retry_of_run_id": ("VARCHAR(36) REFERENCES conversation_runs(id) ON DELETE SET NULL"),
            "shell_policy_json": "TEXT NOT NULL DEFAULT ''",
            "shell_policy_hash": "VARCHAR(64) NOT NULL DEFAULT ''",
            "network_provider": "VARCHAR(24) NOT NULL DEFAULT ''",
            "network_snapshot_json": "TEXT NOT NULL DEFAULT '{}'",
            "network_policy_hash": "VARCHAR(64) NOT NULL DEFAULT ''",
            "tool_schema_tokens": "INTEGER NOT NULL DEFAULT 0",
            "tool_schema_hash": "VARCHAR(64) NOT NULL DEFAULT ''",
            "skill_catalog_json": (
                "TEXT NOT NULL DEFAULT '{\"version\":2,\"skills\":[]}'"
            ),
            "skill_catalog_tokens": "INTEGER NOT NULL DEFAULT 0",
            "active_skill_json": "TEXT NOT NULL DEFAULT '{}'",
            "active_skill_tokens": "INTEGER NOT NULL DEFAULT 0",
            "reverted_at": "DATETIME",
            "code_validation_stale": "BOOLEAN NOT NULL DEFAULT 0",
            "permission_mode": "VARCHAR(24) NOT NULL DEFAULT 'auto'",
        },
        "context_generations": {
            "history_projection_json": (
                'TEXT NOT NULL DEFAULT \'{"version":1,"turns":[]}\''
            ),
            "source_run_id": "VARCHAR(36)",
            "source_group_seq": "INTEGER NOT NULL DEFAULT 0",
            "trigger_tokens": "INTEGER NOT NULL DEFAULT 0",
            "target_tokens": "INTEGER NOT NULL DEFAULT 0",
        },
        "messages": {
            "is_context_only": "BOOLEAN NOT NULL DEFAULT 0",
        },
        "model_call_usage": {
            "purpose": "VARCHAR(32) NOT NULL DEFAULT 'tool_decision'",
            "latency_ms": "INTEGER NOT NULL DEFAULT 0",
            "cold_start_reason": "VARCHAR(40) NOT NULL DEFAULT ''",
        },
        "tool_executions": {
            "effect": "VARCHAR(24) NOT NULL DEFAULT 'mutating'",
            "side_effect_started": "BOOLEAN NOT NULL DEFAULT 0",
        },
        "tool_approvals": {
            "decision": "VARCHAR(24) NOT NULL DEFAULT ''",
        },
        "run_checkpoints": {
            "context_digest": "VARCHAR(64) NOT NULL DEFAULT ''",
            "permission_mode": "VARCHAR(24) NOT NULL DEFAULT 'auto'",
        },
    }
    rebuild_research_step_tables(engine, _sqlite_database_path(), Base.metadata)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version VARCHAR(120) PRIMARY KEY)"
        )
        chat_schema_version = "20260714_chat_system_v2"
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (chat_schema_version,),
        ).first()
        chat_tables_reset = False
        if not migrated:
            _reset_chat_tables(connection)
            chat_tables_reset = True
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (chat_schema_version,),
            )
        project_chat_version = "20260716_project_scoped_chat_v1"
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (project_chat_version,),
        ).first()
        if not migrated:
            if not chat_tables_reset:
                _reset_chat_tables(connection)
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (project_chat_version,),
            )
            violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"项目聊天表迁移后外键校验失败: {violations[:3]}")
            reset_run_artifacts = True
        remove_agents_migration = "20260714_remove_legacy_agents"
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (remove_agents_migration,),
        ).first()
        if not migrated:
            for table in (
                "agent_tool_executions",
                "agent_events",
                "agent_research_subtasks",
                "agent_tasks",
            ):
                connection.exec_driver_sql(f"DROP TABLE IF EXISTS {table}")
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (remove_agents_migration,),
            )
        approval_index_migration = "20260716_active_run_includes_approval"
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (approval_index_migration,),
        ).first()
        if not migrated and "conversation_runs" in inspect(connection).get_table_names():
            connection.exec_driver_sql("DROP INDEX IF EXISTS uq_active_conversation_run")
            connection.exec_driver_sql(
                "CREATE UNIQUE INDEX uq_active_conversation_run ON conversation_runs "
                "(conversation_id) WHERE status IN "
                "('queued', 'running', 'canceling', 'awaiting_approval')"
            )
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (approval_index_migration,),
            )
        for table, additions in table_additions.items():
            if table not in inspector.get_table_names():
                continue
            columns = {column["name"] for column in inspector.get_columns(table)}
            for name, definition in additions.items():
                if name not in columns:
                    connection.exec_driver_sql(
                        f"ALTER TABLE {table} ADD COLUMN {name} {definition}"
                    )
        migrate_context_generations(connection)
        migrate_context_runtime(connection)
        migrate_checkpoint_digests(connection)
        migrate_tool_arguments(connection)
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (SKILL_SNAPSHOT_CUTOVER,),
        ).first()
        if not migrated:
            rows = connection.exec_driver_sql(
                "SELECT id, assistant_message_id, tool_checkpoint_json "
                "FROM conversation_runs WHERE status IN "
                "('queued', 'running', 'canceling', 'awaiting_approval') "
                "AND (skill_catalog_json LIKE '%\"version\":1%' "
                "OR active_skill_json != '{}')"
            ).mappings()
            _cancel_cutover_runs(
                connection,
                rows,
                "运行使用旧版 Skill 快照，已取消；请重新发送任务",
            )
            connection.exec_driver_sql(
                "UPDATE conversation_runs SET "
                "skill_catalog_json = '{\"version\":2,\"skills\":[]}', "
                "skill_catalog_tokens = 0, active_skill_json = '{}', "
                "active_skill_tokens = 0"
            )
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (SKILL_SNAPSHOT_CUTOVER,),
            )
        connection.exec_driver_sql(
            "UPDATE conversation_runs SET generation_id = ("
            "SELECT current_generation_id FROM conversations "
            "WHERE conversations.id = conversation_runs.conversation_id) "
            "WHERE generation_id IS NULL"
        )
        connection.exec_driver_sql(
            "UPDATE conversation_runs SET initial_generation_id = generation_id "
            "WHERE initial_generation_id IS NULL"
        )
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (SHELL_TOOL_CUTOVER,),
        ).first()
        if not migrated:
            _cancel_obsolete_execution_checkpoints(connection)
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (SHELL_TOOL_CUTOVER,),
            )
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (SHELL_PREFLIGHT_CUTOVER,),
        ).first()
        if not migrated:
            _cutover_shell_preflight_v2(connection)
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (SHELL_PREFLIGHT_CUTOVER,),
            )
        remove_deep_research(connection, settings.artifact_dir)
        obsolete_columns = {
            "messages": ("failure_stage", "locally_retryable"),
            "conversation_runs": ("attempt_revision",),
            "knowledge_bases": (
                "planner_profile_id",
                "local_fallback_profile_id",
            ),
            "evaluation_cases": (
                "relevant_document_ids_json",
                "relevant_chunk_ids_json",
            ),
            "evaluation_runs": ("results_json",),
        }
        for table, names in obsolete_columns.items():
            if table not in inspect(connection).get_table_names():
                continue
            for name in names:
                columns = {column["name"] for column in inspect(connection).get_columns(table)}
                if name in columns:
                    connection.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN {name}")
        connection.exec_driver_sql(
            "UPDATE messages SET status = 'failed', error = '模型未返回正文，请重新发送' "
            "WHERE role = 'assistant' AND trim(content) = '' AND status = 'succeeded'"
        )
        connection.exec_driver_sql(
            "UPDATE messages SET model_label = COALESCE(("
            "SELECT model_profiles.name || ' · ' || model_profiles.model "
            "FROM conversations JOIN model_profiles "
            "ON model_profiles.id = conversations.chat_profile_id "
            "WHERE conversations.id = messages.conversation_id), '') "
            "WHERE role = 'assistant' AND model_label = ''"
        )
        connection.exec_driver_sql(
            "UPDATE model_profiles SET context_window = "
            "200000 "
            "WHERE kind = 'chat' AND context_window IS NULL"
        )
        local_models_disabled_migration = "20260714_local_models_disabled_by_default"
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (local_models_disabled_migration,),
        ).first()
        if not migrated:
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (local_models_disabled_migration,),
            )
        local_rag_defaults_migration = "20260714_local_rag_defaults_v1"
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (local_rag_defaults_migration,),
        ).first()
        if not migrated:
            local_condition = (
                "provider = 'ollama' OR lower(base_url) LIKE '%localhost%' "
                "OR lower(base_url) LIKE '%127.0.0.1%' OR lower(base_url) LIKE '%:11434%'"
            )
            if not settings.local_chat_enabled:
                connection.exec_driver_sql(
                    "UPDATE model_profiles SET is_enabled = 0, is_default = 0 "
                    f"WHERE kind = 'chat' AND ({local_condition})"
                )
            if settings.local_embedding_enabled:
                connection.exec_driver_sql(
                    "UPDATE model_profiles SET is_enabled = 1 "
                    f"WHERE kind = 'embedding' AND ({local_condition})"
                )
                has_default = connection.exec_driver_sql(
                    "SELECT 1 FROM model_profiles WHERE kind = 'embedding' "
                    "AND is_enabled = 1 AND is_default = 1 LIMIT 1"
                ).first()
                if not has_default:
                    local_embedding = connection.exec_driver_sql(
                        "SELECT id FROM model_profiles WHERE kind = 'embedding' "
                        f"AND ({local_condition}) ORDER BY created_at LIMIT 1"
                    ).first()
                    if local_embedding:
                        connection.exec_driver_sql(
                            "UPDATE model_profiles SET is_default = 1 WHERE id = ?",
                            (local_embedding[0],),
                        )
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (local_rag_defaults_migration,),
            )
        local_models_off_migration = "20260718_local_models_off_by_default_v2"
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (local_models_off_migration,),
        ).first()
        if not migrated:
            local_condition = (
                "provider = 'ollama' OR lower(base_url) LIKE '%localhost%' "
                "OR lower(base_url) LIKE '%127.0.0.1%' OR lower(base_url) LIKE '%:11434%'"
            )
            if not settings.local_chat_enabled:
                connection.exec_driver_sql(
                    "UPDATE model_profiles SET is_enabled = 0, is_default = 0 "
                    f"WHERE kind = 'chat' AND ({local_condition})"
                )
            if not settings.local_embedding_enabled:
                connection.exec_driver_sql(
                    "UPDATE model_profiles SET is_enabled = 0, is_default = 0 "
                    f"WHERE kind = 'embedding' AND ({local_condition})"
                )
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (local_models_off_migration,),
            )
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (GLOBAL_CHAT_OUTPUT_BUDGET,),
        ).first()
        if not migrated:
            connection.exec_driver_sql(
                "UPDATE model_profiles SET max_output_tokens = ? WHERE kind = 'chat'",
                (CHAT_MAX_OUTPUT_TOKENS,),
            )
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (GLOBAL_CHAT_OUTPUT_BUDGET,),
            )
        connection.exec_driver_sql(
            "UPDATE model_profiles SET model = 'qwen3-embedding:0.6b-rag' "
            "WHERE kind = 'embedding' AND model = 'qwen3-embedding:0.6b' "
            "AND (lower(base_url) LIKE '%localhost%' OR lower(base_url) LIKE '%127.0.0.1%')"
        )
        if reset_run_artifacts:
            run_artifacts = settings.artifact_dir / "runs"
            if run_artifacts.exists():
                shutil.rmtree(run_artifacts)
