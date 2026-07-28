from app.features.chat.runs.models import ConversationRun
from app.features.projects.models import Project
from app.persistence.migrations import runner as migrations
from app.persistence.migrations.tool_runtime import MIGRATION_ID
from app.persistence.models import Conversation, Message, ModelProfile
from tests.context_test_utils import activate_conversation, message_pair


def test_tool_protocol_cutover_cancels_only_active_pre_v3_runs(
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
