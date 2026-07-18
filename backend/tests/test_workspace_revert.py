import shutil
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.features.chat.models import (
    ConversationRun,
    RunEvent,
    ToolExecution,
    WorkspacePatch,
)
from app.features.chat.mutation_recorder import WorkspaceMutationRecorder
from app.features.chat.workspace_change_routes import (
    get_workspace_changes,
    revert_workspace_changes,
)
from tests.context_test_utils import activate_conversation, message_pair
from app.features.chat.scope import RunScopeSnapshot
from app.features.chat.workspace_revert import (
    WorkspaceRevertConflict,
    prepare_workspace_reversion,
)
from app.features.projects.models import Project
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.tool_contracts import ToolContext, ToolRegistry, ToolResult, ToolSpec
from app.runtime.tool_runtime import ToolRuntime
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


def _cleanup(workspace: Workspace, ids: dict[str, str]) -> None:
    with SessionLocal() as session:
        session.execute(delete(RunEvent).where(RunEvent.run_id == ids["run"]))
        session.execute(delete(WorkspacePatch).where(WorkspacePatch.run_id == ids["run"]))
        session.execute(delete(ToolExecution).where(ToolExecution.run_id == ids["run"]))
        session.execute(delete(ConversationRun).where(ConversationRun.id == ids["run"]))
        session.execute(delete(Message).where(Message.conversation_id == ids["conversation"]))
        session.execute(delete(Conversation).where(Conversation.id == ids["conversation"]))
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

        monkeypatch.setattr("app.features.chat.workspace_revert.os.replace", fail_one_restore)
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
