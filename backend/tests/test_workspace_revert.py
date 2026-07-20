import shutil
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.features.chat.runs.models import (
    ConversationRun,
    RunEvent,
    ToolExecution,
    WorkspacePatch,
)
from app.features.chat.workspace.mutations import WorkspaceMutationRecorder
from app.features.chat.api.workspace_changes import (
    fork_run,
    get_workspace_changes,
    rollback_to_run,
    revert_workspace_changes,
)
from app.features.chat.runs.checkpoints import create_terminal_checkpoint
from app.features.chat.context.models import RunCheckpoint
from app.features.chat.context.store import delete_conversation_context
from app.features.chat.api.conversations import list_messages
from app.features.chat.runs.cleanup import delete_conversation_runs
from app.features.chat.api.schemas import RunRollbackCreate
from tests.context_test_utils import activate_conversation, message_pair
from app.features.chat.scope import RunScopeSnapshot
from app.features.chat.workspace.revert import (
    WorkspaceRevertConflict,
    prepare_workspace_reversion,
)
from app.features.projects.models import Project
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.tools.contracts import ToolContext, ToolRegistry, ToolResult, ToolSpec
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.workspace.paths import Workspace


class ChangeInput(BaseModel):
    pass


async def _captured_run(tmp_path: Path):
    workspace_root = tmp_path / "project"
    workspace_root.mkdir()
    (workspace_root / "modify.py").write_text("original\n", encoding="utf-8")
    (workspace_root / "delete.py").write_text("restore me\n", encoding="utf-8")
    workspace = Workspace.open(str(workspace_root))
    init_database()
    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"revert-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="revert-test",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name="revert-project",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)
        user, assistant = message_pair(conversation, "修改项目")
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=conversation.current_generation_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            status="running",
            model_profile_id=profile.id,
            scope_json=RunScopeSnapshot().model_dump_json(),
            workspace_root=str(workspace.root),
        )
        session.add(run)
        session.flush()
        execution = ToolExecution(
            run_id=run.id,
            call_id="mutate",
            tool_name="mutate",
            effect="mutating",
            side_effect_started=True,
            status="running",
        )
        session.add(execution)
        session.commit()
        ids = {
            "run": run.id,
            "conversation": conversation.id,
            "project": project.id,
            "profile": profile.id,
            "assistant": assistant.id,
        }

    async def mutate(_context, _value):
        (workspace_root / "modify.py").write_text("changed\n", encoding="utf-8")
        (workspace_root / "new.py").write_text("created\n", encoding="utf-8")
        (workspace_root / "delete.py").unlink()
        (workspace_root / "build").mkdir()
        (workspace_root / "build" / "result.bin").write_bytes(b"\x00result")
        return ToolResult({}, "修改完成")

    spec = ToolSpec(
        "mutate",
        "修改",
        "修改项目",
        ChangeInput,
        mutate,
        lambda _value: [],
        effect="mutating",
    )
    runtime = ToolRuntime(
        ToolRegistry([spec]),
        mutation_recorder=WorkspaceMutationRecorder(workspace),
    )
    await runtime.invoke(
        ToolContext(ids["run"]),
        runtime.prepare("mutate", {}),
        artifact_call_id="mutate",
    )
    with SessionLocal() as session:
        run = session.get(ConversationRun, ids["run"])
        execution = session.scalar(
            select(ToolExecution).where(ToolExecution.run_id == run.id)
        )
        run.status = "failed"
        run.stage = "failed"
        execution.status = "completed"
        session.get(Message, ids["assistant"]).status = "failed"
        session.commit()
    return workspace, workspace_root, ids


async def _append_second_mutation(
    workspace: Workspace,
    workspace_root: Path,
    ids: dict[str, str],
) -> str:
    with SessionLocal() as session:
        conversation = session.get(Conversation, ids["conversation"])
        first = session.get(ConversationRun, ids["run"])
        user, assistant = message_pair(
            conversation,
            "继续修改",
            assistant_content="第二次完成",
            start_seq=3,
        )
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=conversation.current_generation_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            status="running",
            model_profile_id=first.model_profile_id,
            scope_json=first.scope_json,
            workspace_root=first.workspace_root,
        )
        session.add(run)
        session.flush()
        session.add(
            ToolExecution(
                run_id=run.id,
                call_id="mutate-second",
                tool_name="mutate",
                effect="mutating",
                side_effect_started=True,
                status="running",
            )
        )
        session.commit()
        run_id = run.id

    async def mutate(_context, _value):
        (workspace_root / "modify.py").write_text("later\n", encoding="utf-8")
        return ToolResult({}, "再次修改完成")

    runtime = ToolRuntime(
        ToolRegistry(
            [
                ToolSpec(
                    "mutate",
                    "修改",
                    "修改项目",
                    ChangeInput,
                    mutate,
                    lambda _value: [],
                    effect="mutating",
                )
            ]
        ),
        mutation_recorder=WorkspaceMutationRecorder(workspace),
    )
    await runtime.invoke(
        ToolContext(run_id),
        runtime.prepare("mutate", {}),
        artifact_call_id="mutate-second",
    )
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        execution = session.scalar(
            select(ToolExecution).where(ToolExecution.run_id == run_id)
        )
        run.status = "succeeded"
        run.stage = "done"
        execution.status = "completed"
        session.commit()
    return run_id


@pytest.mark.asyncio
async def test_checkpoint_fork_and_atomic_both_rollback(tmp_path: Path):
    workspace, root, ids = await _captured_run(tmp_path)
    try:
        with SessionLocal() as session:
            execution = session.scalar(
                select(ToolExecution).where(ToolExecution.run_id == ids["run"])
            )
            source_execution_id = execution.id
            session.add(
                RunEvent(
                    run_id=ids["run"],
                    event_type="tool_completed",
                    status="succeeded",
                    title="修改完成",
                    tool_execution_id=execution.id,
                )
            )
            session.commit()
        first_checkpoint = await create_terminal_checkpoint(ids["run"])
        second_run_id = await _append_second_mutation(workspace, root, ids)
        await create_terminal_checkpoint(second_run_id)
        assert (root / "modify.py").read_text(encoding="utf-8") == "later\n"

        with SessionLocal() as session:
            forked = await fork_run(ids["run"], session)
            assert forked.workspace_consistent is False
            fork_id = forked.conversation.id
        with SessionLocal() as session:
            visible = list_messages(fork_id, session)
            assert [item.content for item in visible] == ["修改项目", ""]
            copied_messages = list(
                session.scalars(
                    select(Message).where(Message.conversation_id == fork_id)
                )
            )
            assert len(copied_messages) == 2
            assert all(not item.is_context_only for item in copied_messages)
            copied_run = session.scalar(
                select(ConversationRun).where(
                    ConversationRun.conversation_id == fork_id
                )
            )
            assert copied_run is not None
            assert session.query(ToolExecution).filter_by(run_id=copied_run.id).count() == 1
            copied_event = session.scalar(
                select(RunEvent).where(RunEvent.run_id == copied_run.id)
            )
            assert copied_event is not None
            assert copied_event.tool_execution_id != source_execution_id

        with SessionLocal() as session:
            result = await rollback_to_run(
                ids["run"],
                RunRollbackCreate(mode="both"),
                session,
            )
            assert result.checkpoint_id == first_checkpoint.id
            assert result.workspace_reverted is True
            assert result.code_validation_invalidated == 1
            assert result.context_workspace_consistent is True

        assert (root / "modify.py").read_text(encoding="utf-8") == "changed\n"
        with SessionLocal() as session:
            conversation = session.get(Conversation, ids["conversation"])
            visible = list_messages(conversation.id, session)
            assert len(visible) == 2
            assert session.scalar(
                select(RunCheckpoint).where(RunCheckpoint.run_id == second_run_id)
            )
            second = session.get(ConversationRun, second_run_id)
            assert second.branch_id != conversation.current_branch_id
            assert second.code_validation_stale is True
            assert session.query(Message).filter_by(
                conversation_id=conversation.id
            ).count() == 4
    finally:
        _cleanup(workspace, ids)


@pytest.mark.asyncio
async def test_both_rollback_restores_workspace_when_database_commit_fails(
    tmp_path: Path,
    monkeypatch,
):
    workspace, root, ids = await _captured_run(tmp_path)
    try:
        await create_terminal_checkpoint(ids["run"])
        second_run_id = await _append_second_mutation(workspace, root, ids)
        await create_terminal_checkpoint(second_run_id)
        with SessionLocal() as session:
            original_branch = session.get(
                Conversation, ids["conversation"]
            ).current_branch_id

            def fail_commit() -> None:
                raise RuntimeError("injected rollback commit failure")

            monkeypatch.setattr(session, "commit", fail_commit)
            with pytest.raises(RuntimeError, match="injected rollback commit failure"):
                await rollback_to_run(
                    ids["run"],
                    RunRollbackCreate(mode="both"),
                    session,
                )

        assert (root / "modify.py").read_text(encoding="utf-8") == "later\n"
        with SessionLocal() as session:
            conversation = session.get(Conversation, ids["conversation"])
            assert conversation.current_branch_id == original_branch
            assert session.get(ConversationRun, second_run_id).branch_id == original_branch
    finally:
        _cleanup(workspace, ids)


def _cleanup(workspace: Workspace, ids: dict[str, str]) -> None:
    with SessionLocal() as session:
        conversation_ids = list(
            session.scalars(
                select(Conversation.id).where(Conversation.project_id == ids["project"])
            )
        )
        delete_conversation_runs(session, conversation_ids)
        session.execute(delete(Message).where(Message.conversation_id.in_(conversation_ids)))
        for conversation_id in conversation_ids:
            delete_conversation_context(session, conversation_id)
        session.execute(delete(Conversation).where(Conversation.id.in_(conversation_ids)))
        session.execute(delete(Project).where(Project.id == ids["project"]))
        session.execute(delete(ModelProfile).where(ModelProfile.id == ids["profile"]))
        session.commit()
    shutil.rmtree(
        get_settings().workspace_snapshot_dir / f"{workspace.workspace_id}.git",
        ignore_errors=True,
    )


@pytest.mark.asyncio
async def test_terminal_run_reverts_source_once_but_keeps_build_artifacts(tmp_path: Path):
    workspace, root, ids = await _captured_run(tmp_path)
    try:
        with SessionLocal() as session:
            changes = get_workspace_changes(ids["run"], session)
            assert changes.source_change_count == 3
            assert changes.metadata_change_count == 1
            reverted = await revert_workspace_changes(ids["run"], session)
            assert reverted.reverted_at is not None
            assert reverted.can_revert is False
            assert reverted.workspace_change_count == 4
        assert (root / "modify.py").read_text(encoding="utf-8") == "original\n"
        assert (root / "delete.py").read_text(encoding="utf-8") == "restore me\n"
        assert not (root / "new.py").exists()
        assert (root / "build" / "result.bin").read_bytes() == b"\x00result"
        with SessionLocal() as session:
            with pytest.raises(HTTPException) as exc_info:
                await revert_workspace_changes(ids["run"], session)
            assert exc_info.value.status_code == 409
    finally:
        _cleanup(workspace, ids)


@pytest.mark.asyncio
async def test_revert_conflict_and_filesystem_failure_leave_all_files_unchanged(
    monkeypatch,
    tmp_path: Path,
):
    workspace, root, ids = await _captured_run(tmp_path)
    try:
        with SessionLocal() as session:
            patches = list(
                session.scalars(
                    select(WorkspacePatch)
                    .where(WorkspacePatch.run_id == ids["run"])
                    .order_by(WorkspacePatch.created_at, WorkspacePatch.id)
                )
            )
        (root / "modify.py").write_text("external edit\n", encoding="utf-8")
        with pytest.raises(WorkspaceRevertConflict) as exc_info:
            prepare_workspace_reversion(workspace, patches)
        assert exc_info.value.paths == ["modify.py"]
        assert (root / "new.py").read_text(encoding="utf-8") == "created\n"
        assert not (root / "delete.py").exists()

        (root / "modify.py").write_text("changed\n", encoding="utf-8")
        reversion = prepare_workspace_reversion(workspace, patches)
        original_replace = __import__("os").replace
        failed = False

        def fail_one_restore(source, target):
            nonlocal failed
            if (
                not failed
                and Path(source).name == "modify.py"
                and "backup" in Path(target).name
            ):
                failed = True
                raise OSError("injected revert failure")
            return original_replace(source, target)

        monkeypatch.setattr("app.features.chat.workspace.revert.os.replace", fail_one_restore)
        with pytest.raises(OSError, match="injected revert failure"):
            reversion.apply()
        assert (root / "modify.py").read_text(encoding="utf-8") == "changed\n"
        assert (root / "new.py").read_text(encoding="utf-8") == "created\n"
        assert not (root / "delete.py").exists()
        assert not list(root.glob(".rag-revert-*"))
    finally:
        _cleanup(workspace, ids)


@pytest.mark.asyncio
async def test_database_commit_failure_rolls_back_applied_workspace_revert(
    monkeypatch,
    tmp_path: Path,
):
    workspace, root, ids = await _captured_run(tmp_path)
    try:
        with SessionLocal() as session:
            def fail_commit():
                raise RuntimeError("injected database failure")

            monkeypatch.setattr(session, "commit", fail_commit)
            with pytest.raises(RuntimeError, match="injected database failure"):
                await revert_workspace_changes(ids["run"], session)

        assert (root / "modify.py").read_text(encoding="utf-8") == "changed\n"
        assert (root / "new.py").read_text(encoding="utf-8") == "created\n"
        assert not (root / "delete.py").exists()
        assert not list(root.glob(".rag-revert-*"))
        with SessionLocal() as session:
            assert session.get(ConversationRun, ids["run"]).reverted_at is None
    finally:
        _cleanup(workspace, ids)
