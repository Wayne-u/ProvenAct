from sqlalchemy import select

from app.features.chat.runs.models import (
    ConversationPermissionGrant,
    ConversationRun,
    ToolApproval,
    ToolExecution,
)
from app.features.projects.models import Project
from app.persistence.migrations import runner as migrations
from app.persistence.models import Conversation, Message, ModelProfile
from tests.context_test_utils import activate_conversation, message_pair


def _conversation(test_db, project_name: str):
    project_root = test_db.root / project_name
    project_root.mkdir()
    session = test_db.session_factory()
    profile = ModelProfile(
        name=f"{project_name} profile",
        kind="chat",
        provider="openai_compatible",
        base_url="https://example.test/v1",
        model="test-model",
        context_window=32_000,
        max_output_tokens=2_000,
    )
    project = Project(
        name=project_name,
        root_path=str(project_root),
        root_key=str(project_root).casefold(),
    )
    session.add_all([profile, project])
    session.flush()
    conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
    activate_conversation(session, conversation)
    return session, profile, conversation, project_root


def test_shell_cutover_cancels_only_active_legacy_execution_checkpoints(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    migrations.migrate_database()
    session, profile, conversation, project_root = _conversation(
        test_db, "shell-cutover-project"
    )
    checkpoint = (
        '{"version":1,"state":{"pending_calls":[]},'
        '"tool_names":["apply_patch","execute_command"]}'
    )
    runs = []
    for index, status in enumerate(("awaiting_approval", "succeeded")):
        user, assistant = message_pair(
            conversation,
            status,
            assistant_content="done" if status == "succeeded" else "",
            assistant_status=status if status == "succeeded" else "running",
            start_seq=index * 2 + 1,
        )
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(project_root),
            status=status,
            stage=status,
            tool_checkpoint_json=checkpoint,
        )
        session.add(run)
        session.flush()
        runs.append((run.id, assistant.id))
    session.add(
        ToolApproval(
            run_id=runs[0][0],
            call_id="legacy-call",
            tool_name="execute_command",
            rule_key="legacy-rule",
        )
    )
    session.commit()
    session.close()

    with test_db.engine.begin() as connection:
        connection.exec_driver_sql(
            "DELETE FROM schema_migrations WHERE version = ?",
            (migrations.SHELL_TOOL_CUTOVER,),
        )
    migrations.migrate_database()

    with test_db.session_factory() as session:
        canceled = session.get(ConversationRun, runs[0][0])
        historical = session.get(ConversationRun, runs[1][0])
        approval = session.scalar(
            select(ToolApproval).where(ToolApproval.run_id == canceled.id)
        )
        assert canceled.status == "canceled"
        assert canceled.tool_checkpoint_json == "{}"
        assert session.get(Message, runs[0][1]).status == "canceled"
        assert approval.status == "canceled"
        assert historical.status == "succeeded"
        assert historical.tool_checkpoint_json == checkpoint


def test_preflight_v2_cutover_cancels_old_checkpoint_and_clears_grants(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    migrations.migrate_database()
    session, profile, conversation, project_root = _conversation(
        test_db, "preflight-cutover-project"
    )
    user, assistant = message_pair(conversation, "run", assistant_status="running")
    session.add_all([user, assistant])
    session.flush()
    run = ConversationRun(
        conversation_id=conversation.id,
        branch_id=conversation.current_branch_id,
        user_message_id=user.id,
        assistant_message_id=assistant.id,
        model_profile_id=profile.id,
        scope_json="{}",
        workspace_root=str(project_root),
        status="awaiting_approval",
        stage="awaiting_approval",
        tool_checkpoint_json=(
            '{"version":1,"state":{"groups":[],"pending_calls":[]},'
            '"tool_names":["shell"]}'
        ),
    )
    session.add(run)
    session.flush()
    session.add_all(
        [
            ToolApproval(
                run_id=run.id,
                call_id="old-call",
                tool_name="shell",
                rule_key="old-rule",
            ),
            ToolExecution(
                run_id=run.id,
                call_id="completed-call",
                tool_name="read_file",
                effect="read_only",
                side_effect_started=False,
                status="succeeded",
            ),
            ConversationPermissionGrant(
                conversation_id=conversation.id,
                permission="shell",
                pattern="Get-Item *",
                policy_hash="a" * 64,
            ),
        ]
    )
    session.commit()
    run_id = run.id
    session.close()

    with test_db.engine.begin() as connection:
        connection.exec_driver_sql(
            "DELETE FROM schema_migrations WHERE version = ?",
            (migrations.SHELL_PREFLIGHT_CUTOVER,),
        )
    migrations.migrate_database()

    with test_db.session_factory() as session:
        run = session.get(ConversationRun, run_id)
        approval = session.scalar(
            select(ToolApproval).where(ToolApproval.run_id == run_id)
        )
        execution = session.scalar(
            select(ToolExecution).where(ToolExecution.run_id == run_id)
        )
        assert run.status == "canceled"
        assert run.tool_checkpoint_json == "{}"
        assert approval.status == "canceled"
        assert execution.status == "completed"
        assert session.query(ConversationPermissionGrant).count() == 0
