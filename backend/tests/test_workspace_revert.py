import json
import shutil
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, select, update

from app.core.config import get_settings
from app.features.chat.runs.models import (
    ConversationRun,
    RunEvent,
    ToolExecution,
    WorkspacePatch,
)
from app.features.chat.runs.audit import tool_argument_audit_json
from app.features.chat.workspace.mutations import WorkspaceMutationRecorder
from app.features.chat.api.workspace_changes import (
    _context_reconciliation_paths,
    fork_run,
    get_workspace_changes,
    list_run_checkpoints,
    rollback_to_run,
    revert_workspace_changes,
)
from app.features.chat.runs.checkpoints import (
    create_terminal_checkpoint,
    verify_checkpoint_context,
)
from app.features.chat.context.models import ContextGeneration, RunCheckpoint
from app.features.chat.context.models import ContextArtifact
from app.features.chat.context.history import (
    GenerationHistoryProjection,
    ProjectedHistoryTurn,
)
from app.features.chat.context.tail import ContextTail, TailGroup
from app.features.chat.context.tail import tail_token_count
from app.features.chat.context.store import delete_conversation_context
from app.features.chat.context.rollback import apply_context_rollback
from app.features.chat.context.reconciliation import complete_workspace_reread
from app.features.chat.context.budget import prepare_chat_context
from app.features.chat.api.conversations import list_messages
from app.features.chat.runs.cleanup import delete_conversation_runs
from app.features.chat.api.schemas import RunRollbackCreate
from tests.context_test_utils import activate_conversation, message_pair
from app.features.chat.scope import RunScopeSnapshot
from app.features.tools.tool_output import ReadToolOutputInput, read_tool_output
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.chat.workspace.revert import (
    WorkspaceRevertConflict,
    aggregate_workspace_patches,
    prepare_workspace_reversion,
)
from app.features.projects.models import Project
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.context import serialized_tokens
from app.runtime.tools.artifacts import (
    artifact_metadata,
    persist_large_tool_output,
    resolve_artifact,
)
from app.runtime.tools.contracts import ToolContext, ToolRegistry, ToolResult, ToolSpec
from app.runtime.tools.execution_profile import workspace_write_profile
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.workspace.paths import Workspace


def test_revert_reread_paths_exclude_generated_metadata():
    patches = [
        WorkspacePatch(path="src/tensor.cpp", content_kind="text"),
        WorkspacePatch(path="build/tensor.cpp.obj", content_kind="metadata"),
        WorkspacePatch(path="build/demo.exe", content_kind="metadata"),
    ]

    assert _context_reconciliation_paths(patches) == ["src/tensor.cpp"]


def test_workspace_patch_aggregation_omits_created_then_deleted_paths():
    patches = [
        WorkspacePatch(
            path="temp-skills/demo/SKILL.md",
            content_kind="text",
            before_size=None,
            before_sha256="",
            before_mode=None,
            after_size=42,
            after_sha256="created",
            after_mode=0o644,
        ),
        WorkspacePatch(
            path="temp-skills/demo/SKILL.md",
            content_kind="text",
            before_size=42,
            before_sha256="created",
            before_mode=0o644,
            after_size=None,
            after_sha256="",
            after_mode=None,
        ),
    ]

    assert aggregate_workspace_patches(patches) == []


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
        execution=workspace_write_profile(workspace.root),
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
        execution = session.scalar(select(ToolExecution).where(ToolExecution.run_id == run.id))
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
                    execution=workspace_write_profile(workspace.root),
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
        execution = session.scalar(select(ToolExecution).where(ToolExecution.run_id == run_id))
        run.status = "succeeded"
        run.stage = "done"
        execution.status = "completed"
        session.commit()
    return run_id


@pytest.mark.asyncio
async def test_checkpoint_reports_audited_source_line_changes(tmp_path: Path):
    workspace, _root, ids = await _captured_run(tmp_path)
    try:
        await create_terminal_checkpoint(ids["run"])
        with SessionLocal() as session:
            checkpoints = await list_run_checkpoints(ids["conversation"], session)

        assert checkpoints[0].workspace_change_count == 4
        assert checkpoints[0].added_lines == 2
        assert checkpoints[0].deleted_lines == 2
    finally:
        _cleanup(workspace, ids)


@pytest.mark.asyncio
async def test_checkpoint_fork_and_atomic_both_rollback(tmp_path: Path):
    workspace, root, ids = await _captured_run(tmp_path)
    try:
        with SessionLocal() as session:
            execution = session.scalar(
                select(ToolExecution).where(ToolExecution.run_id == ids["run"])
            )
            source_execution_id = execution.id
            execution.result_json = json.dumps({"artifact_path": ""})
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
        with SessionLocal() as session:
            source_run = session.get(ConversationRun, ids["run"])
            assert first_checkpoint.generation_id != source_run.generation_id
            verify_checkpoint_context(session, first_checkpoint)
        second_run_id = await _append_second_mutation(workspace, root, ids)
        await create_terminal_checkpoint(second_run_id)
        with SessionLocal() as session:
            verify_checkpoint_context(session, first_checkpoint)
        assert (root / "modify.py").read_text(encoding="utf-8") == "later\n"

        with SessionLocal() as session:
            forked = await fork_run(ids["run"], session)
            assert forked.workspace_consistent is False
            fork_id = forked.conversation.id
        with SessionLocal() as session:
            visible = list_messages(fork_id, session)
            assert [item.content for item in visible] == ["修改项目", ""]
            copied_messages = list(
                session.scalars(select(Message).where(Message.conversation_id == fork_id))
            )
            assert len(copied_messages) == 2
            assert all(not item.is_context_only for item in copied_messages)
            copied_run = session.scalar(
                select(ConversationRun).where(ConversationRun.conversation_id == fork_id)
            )
            assert copied_run is not None
            assert session.query(ToolExecution).filter_by(run_id=copied_run.id).count() == 1
            copied_event = session.scalar(select(RunEvent).where(RunEvent.run_id == copied_run.id))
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
            assert session.query(Message).filter_by(conversation_id=conversation.id).count() == 4
    finally:
        _cleanup(workspace, ids)


@pytest.mark.asyncio
async def test_fork_remaps_and_owns_artifact_context_after_source_deletion(
    tmp_path: Path,
):
    workspace, _root, ids = await _captured_run(tmp_path)
    try:
        with SessionLocal() as session:
            run = session.get(ConversationRun, ids["run"])
            execution = session.scalar(select(ToolExecution).where(ToolExecution.run_id == run.id))
            storage_key = persist_large_tool_output(
                run.id,
                execution.call_id,
                {"content": "fork artifact " * 2_000},
                threshold_tokens=1,
            )
            sha256, byte_count, artifact_tokens = artifact_metadata(storage_key)
            execution.result_json = json.dumps({"artifact_path": storage_key})
            session.add(
                ContextArtifact(
                    conversation_id=run.conversation_id,
                    run_id=run.id,
                    kind="tool_result",
                    storage_key=storage_key,
                    sha256=sha256,
                    byte_count=byte_count,
                    token_count=artifact_tokens,
                )
            )
            call_id = "history-output"
            assistant_tool = {
                "role": "assistant",
                "content": "读取完整输出",
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": "read_tool_output",
                            "arguments": json.dumps(
                                {"execution_id": execution.id},
                                separators=(",", ":"),
                            ),
                        },
                    }
                ],
            }
            tool_result = {
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps(
                    {
                        "summary": "完整输出已保存",
                        "execution_id": execution.id,
                        "artifact_path": storage_key,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            }
            group = TailGroup(
                seq=1,
                assistant=assistant_tool,
                results=[tool_result],
                kind="evidence",
                tool_names=["read_tool_output"],
                token_count=serialized_tokens([assistant_tool, tool_result]),
                artifact_execution_ids=[execution.id],
            )
            tail = ContextTail(groups=[group])
            run.context_tail_json = tail.model_dump_json()
            run.context_tail_tokens = tail_token_count(tail)
            generation = session.get(ContextGeneration, run.generation_id)
            generation.history_projection_json = GenerationHistoryProjection(
                turns=[
                    ProjectedHistoryTurn(
                        run_id=run.id,
                        messages=[
                            {"role": "user", "content": "读取输出"},
                            assistant_tool,
                            tool_result,
                            {"role": "assistant", "content": "读取完成"},
                        ],
                    )
                ]
            ).model_dump_json()
            source_execution_id = execution.id
            source_artifact_path = resolve_artifact(storage_key)
            session.commit()

        checkpoint = await create_terminal_checkpoint(ids["run"])
        with SessionLocal() as session:
            forked = await fork_run(ids["run"], session)
            fork_id = forked.conversation.id

        with SessionLocal() as session:
            copied_run = session.scalar(
                select(ConversationRun).where(ConversationRun.conversation_id == fork_id)
            )
            copied_execution = session.scalar(
                select(ToolExecution).where(ToolExecution.run_id == copied_run.id)
            )
            assert copied_execution.id != source_execution_id
            copied_result = json.loads(copied_execution.result_json)
            assert copied_result["artifact_path"] != storage_key
            copied_artifact_path = resolve_artifact(copied_result["artifact_path"])
            copied_tail = ContextTail.model_validate_json(copied_run.context_tail_json)
            assert copied_tail.groups[0].artifact_execution_ids == [copied_execution.id]
            copied_checkpoint = session.scalar(
                select(RunCheckpoint).where(RunCheckpoint.run_id == copied_run.id)
            )
            verify_checkpoint_context(session, copied_checkpoint)
            copied_generation = session.get(ContextGeneration, copied_run.generation_id)
            projection_json = copied_generation.history_projection_json
            assert source_execution_id not in projection_json
            assert storage_key not in projection_json
            assert copied_execution.id in projection_json
            assert copied_result["artifact_path"] in projection_json

        with SessionLocal() as session:
            delete_conversation_runs(session, [ids["conversation"]])
            session.execute(delete(Message).where(Message.conversation_id == ids["conversation"]))
            delete_conversation_context(session, ids["conversation"])
            session.delete(session.get(Conversation, ids["conversation"]))
            session.commit()
        assert not source_artifact_path.exists()
        assert copied_artifact_path.is_file()

        result = await read_tool_output(
            ToolContext(copied_run.id),
            ReadToolOutputInput(execution_id=copied_execution.id, max_chars=200),
        )
        assert "fork artifact" in result.data["content"]
        assert checkpoint.id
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
            original_branch = session.get(Conversation, ids["conversation"]).current_branch_id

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


@pytest.mark.asyncio
async def test_both_rollback_restores_changes_moved_to_an_inactive_branch(tmp_path: Path):
    workspace, root, ids = await _captured_run(tmp_path)
    try:
        await create_terminal_checkpoint(ids["run"])
        second_run_id = await _append_second_mutation(workspace, root, ids)
        await create_terminal_checkpoint(second_run_id)
        with SessionLocal() as session:
            context = await rollback_to_run(
                ids["run"], RunRollbackCreate(mode="context"), session
            )
        assert context.workspace_reverted is False
        assert (root / "modify.py").read_text(encoding="utf-8") == "later\n"

        with SessionLocal() as session:
            both = await rollback_to_run(
                ids["run"], RunRollbackCreate(mode="both"), session
            )

        assert both.workspace_reverted is True
        assert both.context_workspace_consistent is True
        assert (root / "modify.py").read_text(encoding="utf-8") == "changed\n"
    finally:
        _cleanup(workspace, ids)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["code", "context"])
async def test_single_axis_rollback_records_workspace_context_divergence(
    tmp_path: Path,
    mode: str,
):
    workspace, root, ids = await _captured_run(tmp_path)
    try:
        await create_terminal_checkpoint(ids["run"])
        second_run_id = await _append_second_mutation(workspace, root, ids)
        await create_terminal_checkpoint(second_run_id)

        with SessionLocal() as session:
            result = await rollback_to_run(
                ids["run"],
                RunRollbackCreate(mode=mode),
                session,
            )

        with SessionLocal() as session:
            conversation = session.get(Conversation, ids["conversation"])
            generation = session.get(ContextGeneration, conversation.current_generation_id)
            state = json.loads(generation.current_state_json)
            correction = "\n".join(item["text"] for item in state["open_issues"])
            assert state["workspace_reread_required"] is True
            assert state["workspace_reread_paths"] == ["modify.py"]
            assert "modify.py" in {
                item["text"] for item in state["active_files"]
            }
            profile = session.get(ModelProfile, ids["profile"])
            prepared = prepare_chat_context(
                session,
                knowledge_scopes=(),
                conversation=conversation,
                profile=profile,
                current_content="继续",
                folder_ids=[],
                workspace_root=str(workspace.root),
                extra_tools=tuple(chat_workspace_tools(workspace)),
            )
            prompt = "\n".join(message["content"] for message in prepared.messages)
            assert prepared.tool_policy == "required"
            assert prepared.required_first_tool_names == {"read_file"}
            assert "首批工具调用只能使用 read_file" in prompt
            assert "modify.py" in prompt
            if mode == "code":
                assert result.workspace_reverted is True
                assert len(list_messages(conversation.id, session)) == 4
                assert "验证结果已失效" in correction
                assert (root / "modify.py").read_text(encoding="utf-8") == "changed\n"
            else:
                assert result.workspace_reverted is False
                assert result.context_workspace_consistent is False
                assert len(list_messages(conversation.id, session)) == 2
                assert "必须重新读取" in correction
                assert (root / "modify.py").read_text(encoding="utf-8") == "later\n"
    finally:
        _cleanup(workspace, ids)


@pytest.mark.asyncio
async def test_completed_workspace_reread_clears_reconciliation_gate(tmp_path: Path):
    workspace, root, ids = await _captured_run(tmp_path)
    try:
        await create_terminal_checkpoint(ids["run"])
        second_run_id = await _append_second_mutation(workspace, root, ids)
        await create_terminal_checkpoint(second_run_id)
        with SessionLocal() as session:
            await rollback_to_run(
                ids["run"],
                RunRollbackCreate(mode="context"),
                session,
            )

        with SessionLocal() as session:
            conversation = session.get(Conversation, ids["conversation"])
            user, assistant = message_pair(
                conversation,
                "重新读取后继续",
                start_seq=conversation.next_message_seq,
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
                model_profile_id=ids["profile"],
                scope_json=RunScopeSnapshot().model_dump_json(),
                workspace_root=str(workspace.root),
            )
            session.add(run)
            session.flush()
            session.add(
                ToolExecution(
                    run_id=run.id,
                    call_id="reread-modify",
                    tool_name="read_file",
                    effect="read_only",
                    arguments_json=tool_argument_audit_json(
                        {"path": "modify.py"},
                        [{"label": "文件", "value": "modify.py"}],
                    ),
                    result_json=json.dumps({"data": {"path": "modify.py"}}),
                    status="completed",
                )
            )
            revision = conversation.context_revision
            assert complete_workspace_reread(session, run) is True
            generation = session.get(ContextGeneration, run.generation_id)
            state = json.loads(generation.current_state_json)
            assert state["workspace_reread_required"] is False
            assert state["workspace_reread_paths"] == []
            assert not state["open_issues"]
            assert not state["verification"]["pending"]
            assert conversation.context_revision == revision + 1
    finally:
        _cleanup(workspace, ids)


@pytest.mark.asyncio
async def test_context_rollback_cas_rejects_concurrent_revision(tmp_path: Path):
    workspace, _root, ids = await _captured_run(tmp_path)
    try:
        checkpoint = await create_terminal_checkpoint(ids["run"])
        second_run_id = await _append_second_mutation(workspace, workspace.root, ids)
        with SessionLocal() as stale_session:
            conversation = stale_session.get(Conversation, ids["conversation"])
            original_branch = conversation.current_branch_id
            with SessionLocal() as winner:
                winner.execute(
                    update(Conversation)
                    .where(Conversation.id == conversation.id)
                    .values(context_revision=conversation.context_revision + 1)
                )
                winner.commit()

            with pytest.raises(RuntimeError, match="上下文已变化"):
                apply_context_rollback(stale_session, conversation, checkpoint)
            stale_session.rollback()

        with SessionLocal() as session:
            conversation = session.get(Conversation, ids["conversation"])
            assert conversation.current_branch_id == original_branch
            assert session.get(ConversationRun, second_run_id).branch_id == original_branch
    finally:
        _cleanup(workspace, ids)


@pytest.mark.asyncio
async def test_checkpoint_digest_rejects_mutated_snapshot(tmp_path: Path):
    workspace, _root, ids = await _captured_run(tmp_path)
    try:
        checkpoint = await create_terminal_checkpoint(ids["run"])
        with SessionLocal() as session:
            generation = session.get(ContextGeneration, checkpoint.generation_id)
            state = json.loads(generation.current_state_json)
            state["workspace_reread_required"] = True
            generation.current_state_json = json.dumps(state)
            session.commit()

        with SessionLocal() as session:
            with pytest.raises(RuntimeError, match="检查点上下文摘要不匹配"):
                await fork_run(ids["run"], session)
    finally:
        _cleanup(workspace, ids)


@pytest.mark.asyncio
async def test_fork_commit_failure_removes_cloned_artifacts(
    tmp_path: Path,
    monkeypatch,
):
    workspace, _root, ids = await _captured_run(tmp_path)
    try:
        with SessionLocal() as session:
            run = session.get(ConversationRun, ids["run"])
            execution = session.scalar(select(ToolExecution).where(ToolExecution.run_id == run.id))
            storage_key = persist_large_tool_output(
                run.id,
                execution.call_id,
                {"content": "commit failure artifact " * 1_000},
                threshold_tokens=1,
            )
            sha256, byte_count, artifact_tokens = artifact_metadata(storage_key)
            execution.result_json = json.dumps({"artifact_path": storage_key})
            session.add(
                ContextArtifact(
                    conversation_id=run.conversation_id,
                    run_id=run.id,
                    kind="tool_result",
                    storage_key=storage_key,
                    sha256=sha256,
                    byte_count=byte_count,
                    token_count=artifact_tokens,
                )
            )
            session.commit()
        await create_terminal_checkpoint(ids["run"])
        artifact_root = get_settings().run_artifact_dir
        before = {path.name for path in artifact_root.iterdir() if path.is_dir()}

        with SessionLocal() as session:

            def fail_commit() -> None:
                raise RuntimeError("injected fork commit failure")

            monkeypatch.setattr(session, "commit", fail_commit)
            with pytest.raises(RuntimeError, match="injected fork commit failure"):
                await fork_run(ids["run"], session)

        after = {path.name for path in artifact_root.iterdir() if path.is_dir()}
        assert after == before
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
async def test_running_workspace_changes_report_live_line_totals(tmp_path: Path):
    workspace, _root, ids = await _captured_run(tmp_path)
    try:
        with SessionLocal() as session:
            run = session.get(ConversationRun, ids["run"])
            run.status = "running"
            session.commit()
        with SessionLocal() as session:
            changes = await get_workspace_changes(ids["run"], session)
        assert (changes.added_lines, changes.deleted_lines) == (2, 2)
    finally:
        _cleanup(workspace, ids)


@pytest.mark.asyncio
async def test_terminal_run_reverts_source_once_but_keeps_build_artifacts(tmp_path: Path):
    workspace, root, ids = await _captured_run(tmp_path)
    try:
        with SessionLocal() as session:
            changes = await get_workspace_changes(ids["run"], session)
            assert changes.source_change_count == 3
            assert changes.metadata_change_count == 1
            assert (changes.added_lines, changes.deleted_lines) == (2, 2)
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
            if not failed and Path(source).name == "modify.py" and "backup" in Path(target).name:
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
