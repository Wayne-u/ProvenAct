import json

from sqlalchemy import inspect, select

from app.features.chat.context.models import ContextArtifact
from app.features.chat.context.tail import ContextTail
from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.features.projects.models import Project
from app.persistence.migrations import runner as migrations
from app.persistence.migrations.context_runtime import (
    L3_ONLY_MIGRATION_ID,
    TOOL_ARGUMENTS_MIGRATION_ID,
)
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.context import serialized_tokens
from tests.context_test_utils import activate_conversation, message_pair


def test_context_runtime_cutover_preserves_audit_and_cancels_active_run(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    migrations.migrate_database()
    with test_db.session_factory() as session:
        profile = ModelProfile(
            name="context-cutover",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="context-cutover",
        )
        project = Project(
            name="context-cutover",
            root_path=str(test_db.root),
            root_key=str(test_db.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()

        completed_conversation = Conversation(
            project_id=project.id,
            chat_profile_id=profile.id,
        )
        activate_conversation(session, completed_conversation)
        user, assistant = message_pair(
            completed_conversation,
            "build framework",
            assistant_content="done",
        )
        session.add_all([user, assistant])
        session.flush()
        completed = ConversationRun(
            conversation_id=completed_conversation.id,
            branch_id=completed_conversation.current_branch_id,
            generation_id=completed_conversation.current_generation_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(test_db.root),
            status="succeeded",
        )
        session.add(completed)
        session.flush()
        execution = ToolExecution(
            run_id=completed.id,
            call_id="read",
            tool_name="read_file",
            status="completed",
            result_json=json.dumps({"summary": "read source", "artifact_path": "runs/read.json"}),
        )
        session.add(execution)
        session.flush()
        artifact = ContextArtifact(
            conversation_id=completed_conversation.id,
            run_id=completed.id,
            kind="tool_result",
            storage_key="runs/read.json",
            sha256="a" * 64,
            byte_count=10,
        )
        session.add(artifact)

        active_conversation = Conversation(
            project_id=project.id,
            chat_profile_id=profile.id,
        )
        activate_conversation(session, active_conversation)
        active_user, active_assistant = message_pair(
            active_conversation,
            "continue",
            assistant_status="running",
        )
        session.add_all([active_user, active_assistant])
        session.flush()
        active = ConversationRun(
            conversation_id=active_conversation.id,
            branch_id=active_conversation.current_branch_id,
            generation_id=active_conversation.current_generation_id,
            user_message_id=active_user.id,
            assistant_message_id=active_assistant.id,
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(test_db.root),
            status="running",
        )
        session.add(active)
        session.commit()
        ids = completed.id, execution.id, artifact.id, active.id, active_assistant.id

    with test_db.engine.begin() as connection:
        connection.exec_driver_sql(
            "DELETE FROM schema_migrations WHERE version = ?",
            (L3_ONLY_MIGRATION_ID,),
        )
        connection.exec_driver_sql(
            "DELETE FROM schema_migrations WHERE version = ?",
            (TOOL_ARGUMENTS_MIGRATION_ID,),
        )
        for definition in (
            "context_handoff_json TEXT NOT NULL DEFAULT '{}'",
            "context_handoff_tokens INTEGER NOT NULL DEFAULT 0",
            "context_handoff_group_seq INTEGER NOT NULL DEFAULT 0",
        ):
            connection.exec_driver_sql(
                f"ALTER TABLE conversation_runs ADD COLUMN {definition}"
            )
        assistant_tool = {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "read",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        }
        tool_result = {
            "role": "tool",
            "tool_call_id": "read",
            "content": '{"summary":"read source"}',
        }
        raw_group = {
            "seq": 1,
            "state": "raw",
            "assistant": assistant_tool,
            "results": [tool_result],
            "internal_messages": [],
            "context_keys": [],
            "kind": "evidence",
            "tool_names": ["read_file"],
            "token_count": serialized_tokens([assistant_tool, tool_result]),
            "execution_ids": [ids[1]],
            "artifact_execution_ids": [ids[1]],
        }
        receipt = {
            **raw_group,
            "seq": 2,
            "state": "receipt",
            "assistant": {"role": "assistant", "content": "legacy receipt"},
            "results": [],
        }
        connection.exec_driver_sql(
            "UPDATE conversation_runs SET context_tail_json = ? WHERE id = ?",
            (
                json.dumps({"version": 1, "groups": [raw_group, receipt]}),
                ids[0],
            ),
        )
    migrations.migrate_database()

    with test_db.session_factory() as session:
        completed = session.get(ConversationRun, ids[0])
        tail = ContextTail.model_validate_json(completed.context_tail_json)
        assert len(tail.groups) == 1
        assert tail.groups[0].execution_ids == [ids[1]]
        assert session.get(ToolExecution, ids[1]) is not None
        assert session.get(ContextArtifact, ids[2]) is not None
        assert session.get(ConversationRun, ids[3]).status == "canceled"
        assert session.get(Message, ids[4]).status == "canceled"
        assert session.scalar(select(ToolExecution.id).where(ToolExecution.id == ids[1]))
        arguments = json.loads(session.get(ToolExecution, ids[1]).arguments_json)
        assert arguments == {"arguments": {}, "display": [], "version": 1}

    columns = {item["name"] for item in inspect(test_db.engine).get_columns("conversation_runs")}
    assert "tool_current_tokens" not in columns
    generation_columns = {
        item["name"] for item in inspect(test_db.engine).get_columns("context_generations")
    }
    assert "history_projection_json" in generation_columns
