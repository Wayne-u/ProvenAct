from app.features.chat.runs.models import ConversationRun
from app.features.projects.models import Project
from app.persistence.migrations import runner as migrations
from app.persistence.models import Conversation, Message, ModelProfile
from tests.context_test_utils import activate_conversation, message_pair


def test_skill_snapshot_cutover_clears_v1_and_cancels_active_run(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    migrations.migrate_database()
    project_root = test_db.root / "skill-cutover"
    project_root.mkdir()
    with test_db.session_factory() as session:
        profile = ModelProfile(
            name="Skill migration profile",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="test-model",
            context_window=32_000,
            max_output_tokens=2_000,
        )
        project = Project(
            name="Skill migration project",
            root_path=str(project_root),
            root_key=str(project_root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)
        run_ids = []
        for index, status in enumerate(("awaiting_approval", "succeeded")):
            user, assistant = message_pair(
                conversation,
                status,
                assistant_content="done" if status == "succeeded" else "",
                assistant_status="succeeded" if status == "succeeded" else "running",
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
                skill_catalog_json='{"version":1,"skills":[{"content":"old"}]}',
                skill_catalog_tokens=100,
                active_skill_json='{"version":1,"skill":{"content":"old"}}',
                active_skill_tokens=50,
                tool_checkpoint_json='{"version":2}',
            )
            session.add(run)
            session.flush()
            run_ids.append((run.id, assistant.id))
        session.commit()

    with test_db.engine.begin() as connection:
        connection.exec_driver_sql(
            "DELETE FROM schema_migrations WHERE version = ?",
            (migrations.SKILL_SNAPSHOT_CUTOVER,),
        )
    migrations.migrate_database()

    with test_db.session_factory() as session:
        active = session.get(ConversationRun, run_ids[0][0])
        historical = session.get(ConversationRun, run_ids[1][0])
        assert active.status == "canceled"
        assert active.tool_checkpoint_json == "{}"
        assert session.get(Message, run_ids[0][1]).status == "canceled"
        assert historical.status == "succeeded"
        for run in (active, historical):
            assert run.skill_catalog_json == '{"version":2,"skills":[]}'
            assert run.skill_catalog_tokens == 0
            assert run.active_skill_json == "{}"
            assert run.active_skill_tokens == 0
