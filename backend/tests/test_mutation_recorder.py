import asyncio
import hashlib
import threading
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import delete, select

from app.features.chat.runs.models import ConversationRun, ToolExecution, WorkspacePatch
from app.features.chat.workspace.mutations import WorkspaceMutationRecorder
from app.features.tools.code_change import edit_file_tool
from app.features.chat.scope import RunScopeSnapshot
from app.features.projects.models import Project
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.tools.contracts import ToolContext, ToolRegistry, ToolResult, ToolSpec
from app.runtime.tools.execution_profile import workspace_write_profile
from app.runtime.tools.runtime import ToolRuntime
from tests.context_test_utils import activate_conversation, message_pair
from app.runtime.workspace.patcher import PatchOperation, apply_workspace_patch
from app.runtime.workspace import patcher
from app.runtime.workspace.paths import Workspace
from app.runtime.workspace.resources import resource_key


class MutationInput(BaseModel):
    value: int = 2


def _run(workspace: Workspace, label: str) -> tuple[str, str, dict[str, str]]:
    init_database()
    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"mutation-{label}-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="mutation-test",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name=f"mutation-{label}",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)
        user, assistant = message_pair(conversation, "修改代码")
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
            call_id="call-1",
            tool_name="mutate",
            effect="mutating",
            side_effect_started=True,
            status="running",
        )
        session.add(execution)
        session.commit()
        return run.id, execution.id, {
            "conversation": conversation.id,
            "project": project.id,
            "profile": profile.id,
        }


def _cleanup(run_id: str, ids: dict[str, str]) -> None:
    with SessionLocal() as session:
        session.execute(delete(WorkspacePatch).where(WorkspacePatch.run_id == run_id))
        session.execute(delete(ToolExecution).where(ToolExecution.run_id == run_id))
        session.execute(delete(ConversationRun).where(ConversationRun.id == run_id))
        session.execute(delete(Message).where(Message.conversation_id == ids["conversation"]))
        session.execute(delete(Conversation).where(Conversation.id == ids["conversation"]))
        session.execute(delete(Project).where(Project.id == ids["project"]))
        session.execute(delete(ModelProfile).where(ModelProfile.id == ids["profile"]))
        session.commit()


@pytest.mark.asyncio
async def test_parallel_edit_receipts_are_attributed_to_exact_executions(
    tmp_path: Path,
    monkeypatch,
):
    workspace_root = tmp_path / "parallel-edits"
    workspace_root.mkdir()
    first = workspace_root / "first.txt"
    second = workspace_root / "second.txt"
    first.write_text("first\n", encoding="utf-8")
    second.write_text("second\n", encoding="utf-8")
    workspace = Workspace.open(str(workspace_root))
    run_id, first_execution_id, ids = _run(workspace, "parallel-edit")
    with SessionLocal.begin() as session:
        first_execution = session.get(ToolExecution, first_execution_id)
        first_execution.call_id = "call-first"
        first_execution.tool_name = "edit_file"
        second_execution = ToolExecution(
            run_id=run_id,
            call_id="call-second",
            tool_name="edit_file",
            effect="mutating",
            side_effect_started=True,
            status="running",
        )
        session.add(second_execution)
        session.flush()
        second_execution_id = second_execution.id

    original_apply = patcher._apply_workspace_patch
    barrier = threading.Barrier(2)

    def synchronized_apply(bound_workspace, operations):
        barrier.wait(timeout=2)
        return original_apply(bound_workspace, operations)

    monkeypatch.setattr(patcher, "_apply_workspace_patch", synchronized_apply)
    spec = edit_file_tool(workspace)
    runtime = ToolRuntime(
        ToolRegistry([spec]),
        mutation_recorder=WorkspaceMutationRecorder(workspace),
    )
    context = ToolContext(
        run_id,
        resource_versions={
            resource_key(first): hashlib.sha256(first.read_bytes()).hexdigest(),
            resource_key(second): hashlib.sha256(second.read_bytes()).hexdigest(),
        },
    )
    calls = [
        (
            "call-first",
            runtime.prepare(
                "edit_file",
                {
                    "operation": "replace",
                    "path": "first.txt",
                    "old_text": "first",
                    "new_text": "FIRST",
                },
            ),
        ),
        (
            "call-second",
            runtime.prepare(
                "edit_file",
                {
                    "operation": "replace",
                    "path": "second.txt",
                    "old_text": "second",
                    "new_text": "SECOND",
                },
            ),
        ),
    ]
    try:
        await asyncio.gather(
            *[
                runtime.invoke(context, prepared, artifact_call_id=call_id)
                for call_id, prepared in calls
            ]
        )
        with SessionLocal() as session:
            patches = list(
                session.scalars(
                    select(WorkspacePatch)
                    .where(WorkspacePatch.run_id == run_id)
                    .order_by(WorkspacePatch.path)
                )
            )
        assert [
            (item.path, item.tool_execution_id, item.before_tree_id, item.after_tree_id)
            for item in patches
        ] == [
            ("first.txt", first_execution_id, None, None),
            ("second.txt", second_execution_id, None, None),
        ]
        assert first.read_text(encoding="utf-8") == "FIRST\n"
        assert second.read_text(encoding="utf-8") == "SECOND\n"
    finally:
        _cleanup(run_id, ids)


@pytest.mark.asyncio
async def test_runtime_records_patch_and_build_metadata_inside_reentrant_lock(tmp_path: Path):
    workspace_root = tmp_path / "project"
    workspace_root.mkdir()
    source = workspace_root / "main.py"
    source.write_text("value = 1\n", encoding="utf-8")
    workspace = Workspace.open(str(workspace_root))
    run_id, _execution_id, ids = _run(workspace, "record")

    async def mutate(_context, _value):
        await apply_workspace_patch(
            workspace,
            [
                PatchOperation(
                    "replace",
                    "main.py",
                    "value = 2",
                    "value = 1",
                    hashlib.sha256(source.read_bytes()).hexdigest(),
                )
            ],
        )
        (workspace_root / "build").mkdir()
        (workspace_root / "build" / "app.bin").write_bytes(b"\x00binary")
        return ToolResult({}, "修改完成")

    spec = ToolSpec(
        "mutate",
        "修改",
        "修改测试文件",
        MutationInput,
        mutate,
        lambda _value: [],
        execution=workspace_write_profile(workspace.root),
    )
    runtime = ToolRuntime(
        ToolRegistry([spec]),
        mutation_recorder=WorkspaceMutationRecorder(workspace, tmp_path / "stores"),
    )
    try:
        invoked = await runtime.invoke(
            ToolContext(run_id),
            runtime.prepare("mutate", {}),
            artifact_call_id="call-1",
        )
        assert invoked.result.workspace_changes == ("build/app.bin", "main.py")
        with SessionLocal() as session:
            patches = list(
                session.scalars(
                    select(WorkspacePatch)
                    .where(WorkspacePatch.run_id == run_id)
                    .order_by(WorkspacePatch.path)
                )
            )
            assert [(item.path, item.content_kind) for item in patches] == [
                ("build/app.bin", "metadata"),
                ("main.py", "text"),
            ]
            assert patches[1].before_blob_id and patches[1].after_blob_id
    finally:
        _cleanup(run_id, ids)


@pytest.mark.asyncio
async def test_missing_git_blocks_mutation_before_side_effect(monkeypatch, tmp_path: Path):
    workspace_root = tmp_path / "project"
    workspace_root.mkdir()
    marker = workspace_root / "changed.txt"
    workspace = Workspace.open(str(workspace_root))
    run_id, _execution_id, ids = _run(workspace, "no-git")
    called = False

    async def mutate(_context, _value):
        nonlocal called
        called = True
        marker.write_text("changed", encoding="utf-8")
        return ToolResult({}, "修改完成")

    spec = ToolSpec(
        "mutate",
        "修改",
        "修改测试文件",
        MutationInput,
        mutate,
        lambda _value: [],
        execution=workspace_write_profile(workspace.root),
    )
    monkeypatch.setattr("app.runtime.workspace.git_object_store.shutil.which", lambda _: None)
    runtime = ToolRuntime(
        ToolRegistry([spec]),
        mutation_recorder=WorkspaceMutationRecorder(workspace, tmp_path / "stores"),
    )
    try:
        with pytest.raises(RuntimeError, match="Git 不可用"):
            await runtime.invoke(
                ToolContext(run_id),
                runtime.prepare("mutate", {}),
                artifact_call_id="call-1",
            )
        assert called is False
        assert not marker.exists()
    finally:
        _cleanup(run_id, ids)


@pytest.mark.asyncio
async def test_canceled_mutation_captures_actual_workspace_state(tmp_path: Path):
    workspace_root = tmp_path / "project"
    workspace_root.mkdir()
    source = workspace_root / "main.py"
    source.write_text("before\n", encoding="utf-8")
    workspace = Workspace.open(str(workspace_root))
    run_id, _execution_id, ids = _run(workspace, "canceled")
    changed = asyncio.Event()

    async def mutate(_context, _value):
        source.write_text("after\n", encoding="utf-8")
        changed.set()
        await asyncio.Event().wait()
        return ToolResult({}, "不会到达")

    spec = ToolSpec(
        "mutate",
        "修改",
        "修改测试文件",
        MutationInput,
        mutate,
        lambda _value: [],
        execution=workspace_write_profile(workspace.root),
    )
    runtime = ToolRuntime(
        ToolRegistry([spec]),
        mutation_recorder=WorkspaceMutationRecorder(workspace, tmp_path / "stores"),
    )
    try:
        task = asyncio.create_task(
            runtime.invoke(
                ToolContext(run_id),
                runtime.prepare("mutate", {}),
                artifact_call_id="call-1",
            )
        )
        await changed.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with SessionLocal() as session:
            patch = session.scalar(
                select(WorkspacePatch).where(WorkspacePatch.run_id == run_id)
            )
            assert patch.path == "main.py"
            assert patch.before_sha256 != patch.after_sha256
        assert source.read_text(encoding="utf-8") == "after\n"
    finally:
        _cleanup(run_id, ids)


@pytest.mark.asyncio
async def test_cancellation_during_post_snapshot_still_persists_patch(tmp_path: Path):
    workspace_root = tmp_path / "project"
    workspace_root.mkdir()
    source = workspace_root / "main.py"
    source.write_text("before\n", encoding="utf-8")
    workspace = Workspace.open(str(workspace_root))
    run_id, _execution_id, ids = _run(workspace, "post-cancel")

    async def mutate(_context, _value):
        source.write_text("after\n", encoding="utf-8")
        return ToolResult({}, "修改完成")

    spec = ToolSpec(
        "mutate",
        "修改",
        "修改测试文件",
        MutationInput,
        mutate,
        lambda _value: [],
        execution=workspace_write_profile(workspace.root),
    )
    recorder = WorkspaceMutationRecorder(workspace, tmp_path / "stores")
    original_capture_after = recorder._capture_after
    started = threading.Event()
    release = threading.Event()

    def delayed_capture_after(*args):
        started.set()
        release.wait(timeout=2)
        return original_capture_after(*args)

    recorder._capture_after = delayed_capture_after
    runtime = ToolRuntime(ToolRegistry([spec]), mutation_recorder=recorder)
    try:
        task = asyncio.create_task(
            runtime.invoke(
                ToolContext(run_id),
                runtime.prepare("mutate", {}),
                artifact_call_id="call-1",
            )
        )
        assert await asyncio.to_thread(started.wait, 1)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        with SessionLocal() as session:
            patch = session.scalar(
                select(WorkspacePatch).where(WorkspacePatch.run_id == run_id)
            )
            assert patch.before_sha256 != patch.after_sha256
    finally:
        release.set()
        _cleanup(run_id, ids)
