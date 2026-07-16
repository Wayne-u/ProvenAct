from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event, func, inspect, select
from sqlalchemy.orm import sessionmaker

from app.features.chat.models import (
    ConversationRun,
    ResearchStep,
    RunEvent,
    ToolApproval,
    ToolExecution,
)
from app.features.projects.models import Project, ProjectKnowledgeBase
from app.persistence import database
from app.persistence.database import Base
from app.persistence.models import (
    Conversation,
    Document,
    EvaluationCase,
    EvaluationDataset,
    EvaluationResult,
    EvaluationRun,
    IngestionJob,
    KnowledgeBase,
    Message,
    ModelProfile,
)


PROJECT_CHAT_MIGRATION = "20260716_project_scoped_chat_v1"


@pytest.fixture
def isolated_migration_database(tmp_path: Path, monkeypatch):
    database_path = tmp_path / "metadata.db"
    isolated_engine = create_engine(
        f"sqlite:///{database_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(isolated_engine, "connect")
    def enable_foreign_keys(dbapi_connection, _connection_record) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys = ON")

    Base.metadata.create_all(isolated_engine)
    with isolated_engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE schema_migrations (version VARCHAR(120) PRIMARY KEY)"
        )
        connection.exec_driver_sql(
            "INSERT INTO schema_migrations (version) VALUES (?)",
            ("20260714_chat_system_v2",),
        )

    artifact_dir = tmp_path / "artifacts"
    settings = SimpleNamespace(
        data_dir=tmp_path,
        artifact_dir=artifact_dir,
        local_chat_enabled=True,
        local_embedding_enabled=True,
    )
    monkeypatch.setattr(database, "engine", isolated_engine)
    monkeypatch.setattr(database, "settings", settings)
    yield SimpleNamespace(
        engine=isolated_engine,
        session_factory=sessionmaker(bind=isolated_engine, expire_on_commit=False),
        settings=settings,
        root=tmp_path,
    )
    isolated_engine.dispose()


def _seed_legacy_records(test_db) -> dict[str, str]:
    project_root = test_db.root / "project"
    project_root.mkdir()
    source_path = test_db.root / "uploads" / "source.txt"
    source_path.parent.mkdir()
    source_path.write_text("preserve document", encoding="utf-8")

    with test_db.session_factory() as session:
        profile = ModelProfile(
            name="Preserved remote profile",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="preserved-model",
            context_window=128_000,
            max_output_tokens=12_345,
            is_enabled=True,
            is_default=True,
        )
        project = Project(
            name="Preserved project",
            root_path=str(project_root),
            root_key=str(project_root).casefold(),
        )
        knowledge_base = KnowledgeBase(
            name="Preserved knowledge base",
            description="keep",
            evidence_threshold=0.42,
        )
        session.add_all([profile, project, knowledge_base])
        session.flush()
        session.add(
            ProjectKnowledgeBase(
                project_id=project.id,
                knowledge_base_id=knowledge_base.id,
            )
        )
        document = Document(
            knowledge_base_id=knowledge_base.id,
            name="source.txt",
            source_type="file",
            stored_path=str(source_path),
            sha256="a" * 64,
            status="succeeded",
            index_revision="preserved-index",
        )
        dataset = EvaluationDataset(
            knowledge_base_id=knowledge_base.id,
            name="Preserved evaluation",
        )
        session.add_all([document, dataset])
        session.flush()
        case = EvaluationCase(
            dataset_id=dataset.id,
            question="keep?",
            reference_answer="yes",
        )
        evaluation_run = EvaluationRun(
            dataset_id=dataset.id,
            status="succeeded",
        )
        session.add_all([case, evaluation_run])
        session.flush()
        evaluation_result = EvaluationResult(
            run_id=evaluation_run.id,
            case_id=case.id,
            answer="yes",
        )
        preserved_ingestion = IngestionJob(
            knowledge_base_id=knowledge_base.id,
            document_id=document.id,
            job_type="ingest",
            status="succeeded",
        )
        legacy_chat_job = IngestionJob(
            knowledge_base_id=knowledge_base.id,
            document_id=document.id,
            job_type="chat",
            status="succeeded",
        )
        conversation = Conversation(
            project_id=project.id,
            chat_profile_id=profile.id,
            title="Legacy chat",
        )
        session.add_all(
            [evaluation_result, preserved_ingestion, legacy_chat_job, conversation]
        )
        session.flush()
        user_message = Message(
            conversation_id=conversation.id,
            role="user",
            content="legacy question",
        )
        assistant_message = Message(
            conversation_id=conversation.id,
            role="assistant",
            content="legacy answer",
        )
        session.add_all([user_message, assistant_message])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            user_message_id=user_message.id,
            assistant_message_id=assistant_message.id,
            model_profile_id=profile.id,
            scope_json=(
                '{"version":1,"workspace_paths":[],"knowledge_bases":[],'
                '"knowledge_explicit":false,"warnings":[]}'
            ),
            workspace_root=str(project_root),
            status="succeeded",
        )
        session.add(run)
        session.flush()
        step = ResearchStep(
            run_id=run.id,
            step_key="legacy-step",
            position=0,
            title="Legacy research",
            acceptance_criteria="Legacy criteria",
        )
        approval = ToolApproval(
            run_id=run.id,
            call_id="legacy-approval",
            tool_name="shell",
            rule_key="legacy-rule",
        )
        session.add_all([step, approval])
        session.flush()
        execution = ToolExecution(
            run_id=run.id,
            step_id=step.id,
            call_id="legacy-tool",
            tool_name="read_file",
            status="succeeded",
        )
        session.add(execution)
        session.flush()
        session.add(
            RunEvent(
                run_id=run.id,
                event_type="tool",
                title="Legacy event",
                step_id=step.id,
                tool_execution_id=execution.id,
            )
        )
        session.commit()
        ids = {
            "profile": profile.id,
            "project": project.id,
            "knowledge_base": knowledge_base.id,
            "document": document.id,
            "dataset": dataset.id,
            "case": case.id,
            "evaluation_run": evaluation_run.id,
            "evaluation_result": evaluation_result.id,
            "preserved_ingestion": preserved_ingestion.id,
            "legacy_chat_job": legacy_chat_job.id,
            "conversation": conversation.id,
            "user_message": user_message.id,
            "assistant_message": assistant_message.id,
            "run": run.id,
            "step": step.id,
            "approval": approval.id,
            "execution": execution.id,
        }

    run_artifact = test_db.settings.artifact_dir / "runs" / ids["run"] / "tools"
    run_artifact.mkdir(parents=True)
    (run_artifact / "legacy.json").write_text("{}", encoding="utf-8")
    knowledge_artifact = (
        test_db.settings.artifact_dir
        / ids["knowledge_base"]
        / ids["document"]
        / "parsed.json"
    )
    knowledge_artifact.parent.mkdir(parents=True)
    knowledge_artifact.write_text("{}", encoding="utf-8")
    index_file = test_db.root / "lancedb" / "preserved-index"
    index_file.parent.mkdir()
    index_file.write_text("keep", encoding="utf-8")
    ids["source_path"] = str(source_path)
    ids["knowledge_artifact"] = str(knowledge_artifact)
    ids["index_file"] = str(index_file)
    return ids


def _project_migration_marker(engine) -> bool:
    with engine.connect() as connection:
        return bool(
            connection.exec_driver_sql(
                "SELECT 1 FROM schema_migrations WHERE version = ?",
                (PROJECT_CHAT_MIGRATION,),
            ).first()
        )


def test_sqlite_migration_uses_bound_engine_path(isolated_migration_database):
    test_db = isolated_migration_database
    test_db.settings.data_dir = test_db.root / "unrelated-data-dir"

    assert database._sqlite_database_path() == (test_db.root / "metadata.db").resolve()


def test_project_chat_migration_clears_chat_and_preserves_global_data(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    ids = _seed_legacy_records(test_db)

    database.migrate_database()

    with test_db.session_factory() as session:
        profile = session.get(ModelProfile, ids["profile"])
        assert profile.model == "preserved-model"
        assert profile.max_output_tokens == 12_345
        assert session.get(Project, ids["project"]) is not None
        assert session.get(KnowledgeBase, ids["knowledge_base"]) is not None
        assert session.get(
            ProjectKnowledgeBase,
            (ids["project"], ids["knowledge_base"]),
        ) is not None
        assert session.get(Document, ids["document"]).index_revision == "preserved-index"
        assert session.get(EvaluationDataset, ids["dataset"]) is not None
        assert session.get(EvaluationCase, ids["case"]) is not None
        assert session.get(EvaluationRun, ids["evaluation_run"]) is not None
        assert session.get(EvaluationResult, ids["evaluation_result"]) is not None
        assert session.get(IngestionJob, ids["preserved_ingestion"]) is not None
        assert session.get(IngestionJob, ids["legacy_chat_job"]) is None
        assert session.get(Conversation, ids["conversation"]) is None
        assert session.get(Message, ids["user_message"]) is None
        assert session.get(Message, ids["assistant_message"]) is None
        assert session.get(ConversationRun, ids["run"]) is None
        assert session.get(ResearchStep, ids["step"]) is None
        assert session.get(ToolApproval, ids["approval"]) is None
        assert session.get(ToolExecution, ids["execution"]) is None
        assert session.scalar(select(func.count()).select_from(RunEvent)) == 0

        current = Conversation(
            project_id=ids["project"],
            chat_profile_id=ids["profile"],
            title="Current chat",
        )
        session.add(current)
        session.commit()
        current_id = current.id

    assert not (test_db.settings.artifact_dir / "runs").exists()
    assert Path(ids["source_path"]).read_text(encoding="utf-8") == "preserve document"
    assert Path(ids["knowledge_artifact"]).is_file()
    assert Path(ids["index_file"]).read_text(encoding="utf-8") == "keep"

    current_artifact = test_db.settings.artifact_dir / "runs" / "current" / "tools"
    current_artifact.mkdir(parents=True)
    (current_artifact / "keep.json").write_text("{}", encoding="utf-8")
    database.migrate_database()

    with test_db.session_factory() as session:
        assert session.get(Conversation, current_id) is not None
    assert current_artifact.is_dir()
    assert _project_migration_marker(test_db.engine)


def test_project_chat_migration_retries_artifact_cleanup_failure(
    isolated_migration_database,
    monkeypatch,
):
    test_db = isolated_migration_database
    ids = _seed_legacy_records(test_db)
    real_rmtree = database.shutil.rmtree
    attempts = 0

    def fail_once(path: Path) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise PermissionError("artifact is locked")
        real_rmtree(path)

    monkeypatch.setattr(database.shutil, "rmtree", fail_once)
    with pytest.raises(PermissionError, match="artifact is locked"):
        database.migrate_database()

    assert not _project_migration_marker(test_db.engine)
    assert (test_db.settings.artifact_dir / "runs").is_dir()
    with test_db.session_factory() as session:
        assert session.get(Conversation, ids["conversation"]) is not None
        assert session.get(ConversationRun, ids["run"]) is not None

    database.migrate_database()

    assert attempts == 2
    assert _project_migration_marker(test_db.engine)
    assert not (test_db.settings.artifact_dir / "runs").exists()
    with test_db.session_factory() as session:
        assert session.get(Conversation, ids["conversation"]) is None


def test_existing_project_migration_drops_legacy_research_messages_column(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    database.migrate_database()
    assert _project_migration_marker(test_db.engine)
    with test_db.engine.begin() as connection:
        connection.exec_driver_sql(
            "ALTER TABLE research_steps ADD COLUMN messages_json "
            "TEXT NOT NULL DEFAULT '[]'"
        )
    assert "messages_json" in {
        item["name"]
        for item in inspect(test_db.engine).get_columns("research_steps")
    }

    database.migrate_database()

    assert "messages_json" not in {
        item["name"]
        for item in inspect(test_db.engine).get_columns("research_steps")
    }


def test_shell_cutover_cancels_only_active_legacy_execution_checkpoints(
    isolated_migration_database,
):
    test_db = isolated_migration_database
    database.migrate_database()
    project_root = test_db.root / "shell-cutover-project"
    project_root.mkdir()
    checkpoint = (
        '{"version":1,"state":{"pending_calls":[]},'
        '"tool_names":["apply_patch","execute_command"]}'
    )
    with test_db.session_factory() as session:
        profile = ModelProfile(
            name="Shell cutover profile",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="test-model",
            context_window=32_000,
            max_output_tokens=2_000,
        )
        project = Project(
            name="Shell cutover",
            root_path=str(project_root),
            root_key=str(project_root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        session.add(conversation)
        session.flush()

        runs = []
        for status in ("awaiting_approval", "succeeded"):
            user = Message(conversation_id=conversation.id, role="user", content=status)
            assistant = Message(
                conversation_id=conversation.id,
                role="assistant",
                content="done" if status == "succeeded" else "",
                status=status if status == "succeeded" else "running",
            )
            session.add_all([user, assistant])
            session.flush()
            run = ConversationRun(
                conversation_id=conversation.id,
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

    with test_db.engine.begin() as connection:
        connection.exec_driver_sql(
            "DELETE FROM schema_migrations WHERE version = ?",
            (database.SHELL_TOOL_CUTOVER,),
        )
    database.migrate_database()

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


def test_fresh_database_resets_chat_schema_once(
    isolated_migration_database,
    monkeypatch,
):
    test_db = isolated_migration_database
    with test_db.engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM schema_migrations")
    original_reset = database._reset_chat_tables
    reset_count = 0

    def counted_reset(connection) -> None:
        nonlocal reset_count
        reset_count += 1
        original_reset(connection)

    monkeypatch.setattr(database, "_reset_chat_tables", counted_reset)
    database.migrate_database()
    database.migrate_database()

    assert reset_count == 1
    assert _project_migration_marker(test_db.engine)
