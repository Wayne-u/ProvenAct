import json

from sqlalchemy import inspect

from app.features.chat.runs.models import ConversationRun
from app.features.projects.models import Project
from app.features.tasks.models import RuntimeTask
from app.persistence.migrations import runner as migrations
from app.persistence.migrations.tool_runtime import (
    CHECKPOINT_V5_MIGRATION_ID,
    MIGRATION_ID,
    TASK_NOTIFICATION_MIGRATION_ID,
    WAITING_TASK_INDEX_MIGRATION_ID,
    WORKSPACE_RECEIPT_MIGRATION_ID,
)
from app.persistence.models import Conversation, Message, ModelProfile
from tests.context_test_utils import activate_conversation, message_pair


def test_tool_protocol_cutover_cancels_only_active_pre_v4_runs(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    migrations.migrate_database()

    with test_db.session_factory() as session:
        profile = ModelProfile(
            name="tool-protocol",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="test-model",
        )
        project = Project(
            name="tool-protocol",
            root_path=str(test_db.root),
            root_key=str(test_db.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()

        run_ids: list[tuple[str, str]] = []
        for index, status in enumerate(("running", "succeeded")):
            conversation = Conversation(
                project_id=project.id,
                chat_profile_id=profile.id,
            )
            activate_conversation(session, conversation)
            user, assistant = message_pair(
                conversation,
                status,
                assistant_content="done" if status == "succeeded" else "",
                assistant_status="completed" if status == "succeeded" else "running",
                start_seq=index * 2 + 1,
            )
            session.add_all([user, assistant])
            session.flush()
            run = ConversationRun(
                conversation_id=conversation.id,
                branch_id=conversation.current_branch_id,
                generation_id=conversation.current_generation_id,
                user_message_id=user.id,
                assistant_message_id=assistant.id,
                model_profile_id=profile.id,
                scope_json="{}",
                workspace_root=str(test_db.root),
                status=status,
                stage=status,
                tool_protocol_version=2,
            )
            session.add(run)
            session.flush()
            run_ids.append((run.id, assistant.id))
        session.commit()

    with test_db.engine.begin() as connection:
        connection.exec_driver_sql(
            "DELETE FROM schema_migrations WHERE version = ?",
            (MIGRATION_ID,),
        )
    migrations.migrate_database()

    with test_db.session_factory() as session:
        active = session.get(ConversationRun, run_ids[0][0])
        historical = session.get(ConversationRun, run_ids[1][0])
        assert active.status == "canceled"
        assert "旧版工具协议" in active.error
        assert session.get(Message, run_ids[0][1]).status == "canceled"
        assert historical.status == "succeeded"
        assert historical.tool_protocol_version == 2


def test_workspace_patch_receipt_migration_makes_tree_ids_nullable(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    migrations.migrate_database()
    with test_db.engine.begin() as connection:
        connection.exec_driver_sql(
            "DELETE FROM schema_migrations WHERE version = ?",
            (WORKSPACE_RECEIPT_MIGRATION_ID,),
        )
        connection.exec_driver_sql("DROP TABLE workspace_patches")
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
                before_tree_id VARCHAR(40) NOT NULL,
                after_tree_id VARCHAR(40) NOT NULL,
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
        connection.exec_driver_sql(
            "CREATE INDEX ix_workspace_patches_run_id "
            "ON workspace_patches (run_id)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_workspace_patches_tool_execution_id "
            "ON workspace_patches (tool_execution_id)"
        )

    migrations.migrate_database()

    columns = {
        column["name"]: column
        for column in inspect(test_db.engine).get_columns("workspace_patches")
    }
    assert columns["before_tree_id"]["nullable"] is True
    assert columns["after_tree_id"]["nullable"] is True


def test_active_run_index_includes_waiting_task(isolated_migration_database):
    test_db = isolated_migration_database
    migrations.migrate_database()
    with test_db.engine.begin() as connection:
        connection.exec_driver_sql(
            "DELETE FROM schema_migrations WHERE version = ?",
            (WAITING_TASK_INDEX_MIGRATION_ID,),
        )
        connection.exec_driver_sql("DROP INDEX uq_active_conversation_run")
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX uq_active_conversation_run ON conversation_runs "
            "(conversation_id) WHERE status IN "
            "('queued', 'running', 'canceling', 'awaiting_approval')"
        )

    migrations.migrate_database()

    with test_db.engine.connect() as connection:
        definition = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master "
            "WHERE type = 'index' AND name = 'uq_active_conversation_run'"
        ).scalar_one()
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (WAITING_TASK_INDEX_MIGRATION_ID,),
        ).scalar_one()
    assert "'waiting_task'" in definition
    assert migrated == 1


def test_existing_terminal_tasks_are_not_replayed_after_notification_migration(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    migrations.migrate_database()
    with test_db.session_factory() as session:
        profile = ModelProfile(
            name="task-notification",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="test-model",
        )
        project = Project(
            name="task-notification",
            root_path=str(test_db.root),
            root_key=f"{str(test_db.root).casefold()}-task-notification",
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(
            project_id=project.id,
            chat_profile_id=profile.id,
        )
        activate_conversation(session, conversation)
        user, assistant = message_pair(
            conversation,
            "historical task",
            assistant_content="done",
        )
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=conversation.current_generation_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(test_db.root),
            status="succeeded",
        )
        session.add(run)
        session.flush()
        task = RuntimeTask(
            run_id=run.id,
            call_id="historical-task",
            kind="shell_join",
            status="succeeded",
        )
        session.add(task)
        session.commit()
        task_id = task.id
    with test_db.engine.begin() as connection:
        connection.exec_driver_sql(
            "DELETE FROM schema_migrations WHERE version = ?",
            (TASK_NOTIFICATION_MIGRATION_ID,),
        )

    migrations.migrate_database()

    with test_db.session_factory() as session:
        task = session.get(RuntimeTask, task_id)
        assert task.notification_consumed_at is not None


def test_tool_checkpoint_v5_removes_retired_state_fields(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    migrations.migrate_database()
    with test_db.session_factory() as session:
        profile = ModelProfile(
            name="checkpoint-v5",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="test-model",
        )
        project = Project(
            name="checkpoint-v5",
            root_path=str(test_db.root),
            root_key=f"{str(test_db.root).casefold()}-checkpoint-v5",
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(
            project_id=project.id,
            chat_profile_id=profile.id,
        )
        activate_conversation(session, conversation)
        user, assistant = message_pair(conversation, "checkpoint")
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=conversation.current_generation_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(test_db.root),
            status="awaiting_approval",
            stage="awaiting_approval",
            tool_protocol_version=4,
        )
        session.add(run)
        session.commit()
        run_id = run.id
    with test_db.engine.begin() as connection:
        connection.exec_driver_sql(
            "DELETE FROM schema_migrations WHERE version = ?",
            (CHECKPOINT_V5_MIGRATION_ID,),
        )
        checkpoint = (
            '{"version":4,"state":{"initial_messages":[],"guard_reviews":'
            '{"old":{}},"prior_epoch_read_notice_epoch":3},'
            '"tool_names":[],"tool_policy":"disabled","max_rounds":1,'
            '"max_tool_calls":1,"max_output_tokens":1,'
            '"max_tool_result_tokens":0,"max_context_tokens":1}'
        )
        connection.exec_driver_sql(
            "UPDATE conversation_runs SET tool_checkpoint_json = ? WHERE id = ?",
            (checkpoint, run_id),
        )

    migrations.migrate_database()

    with test_db.engine.connect() as connection:
        raw = connection.exec_driver_sql(
            "SELECT tool_checkpoint_json FROM conversation_runs WHERE id = ?",
            (run_id,),
        ).scalar_one()
        migrated = connection.exec_driver_sql(
            "SELECT 1 FROM schema_migrations WHERE version = ?",
            (CHECKPOINT_V5_MIGRATION_ID,),
        ).scalar_one()
    checkpoint = json.loads(raw)
    assert checkpoint["version"] == 5
    assert "guard_reviews" not in checkpoint["state"]
    assert "prior_epoch_read_notice_epoch" not in checkpoint["state"]
    assert migrated == 1


def test_agent_mode_columns_are_added_to_existing_chat_tables(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    migrations.migrate_database()
    with test_db.engine.begin() as connection:
        connection.exec_driver_sql(
            "ALTER TABLE conversation_runs DROP COLUMN agent_mode"
        )
        connection.exec_driver_sql(
            "ALTER TABLE conversations DROP COLUMN agent_mode"
        )

    migrations.migrate_database()

    inspector = inspect(test_db.engine)
    conversation_columns = {
        column["name"]: column
        for column in inspector.get_columns("conversations")
    }
    run_columns = {
        column["name"]: column
        for column in inspector.get_columns("conversation_runs")
    }
    assert conversation_columns["agent_mode"]["default"] == "'default'"
    assert run_columns["agent_mode"]["default"] == "'default'"
