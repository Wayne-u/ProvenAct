import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.features.chat.runs.lifecycle import (
    INTERRUPTED_MUTATION_ERROR,
    recover_canceling_runs,
    recover_interrupted_chat_runs,
)
from app.features.chat.api.runs import cancel_run
from app.features.chat.runs.dispatcher import process_conversation_run
from tests.context_test_utils import activate_conversation, message_pair
from app.features.projects.models import Project
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.execution.command_executor import CommandExecutor, CommandRequest
from app.runtime.tools.state import ToolLoopState
from app.background.worker import JobWorker
from app.runtime.workspace.paths import Workspace


def _running_chat(
    root: Path,
    *,
    effect: str,
    execution_status: str = "running",
    side_effect_started: bool = True,
    call_id: str | None = None,
    checkpoint_json: str = "{}",
) -> str:
    init_database()
    workspace = Workspace.open(str(root))
    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"recovery-{uuid4()}",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.invalid/v1",
            model="test",
            context_window=10_000,
            max_output_tokens=1_000,
        )
        project = Project(
            name=f"recovery-{uuid4()}",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)
        user, assistant = message_pair(conversation, "run", assistant_status="running")
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            status="running",
            stage="tools",
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(workspace.root),
            tool_checkpoint_json=checkpoint_json,
        )
        session.add(run)
        session.flush()
        session.add(
            ToolExecution(
                run_id=run.id,
                call_id=call_id or f"call-{uuid4()}",
                tool_name="edit_file" if effect == "mutating" else "read_file",
                effect=effect,
                side_effect_started=side_effect_started,
                status=execution_status,
            )
        )
        session.commit()
        return run.id


def _approval_checkpoint(completed_call_ids: list[str], pending_call_id: str) -> str:
    state = ToolLoopState([{"role": "user", "content": "run"}])
    for call_id in completed_call_ids:
        state.groups.append(
            {
                "assistant": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "function": {"name": "edit_file", "arguments": "{}"},
                        }
                    ],
                },
                "results": [
                    {"role": "tool", "tool_call_id": call_id, "content": "done"}
                ],
                "context_keys": [],
                "kind": "file_change",
            }
        )
    state.pending_assistant = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": pending_call_id,
                "function": {
                    "name": "shell",
                    "arguments": '{"command":"Write-Output ok"}',
                },
            }
        ],
    }
    state.pending_calls = state.pending_assistant["tool_calls"]
    return json.dumps(
        {
            "version": 3,
            "state": state.to_dict(),
            "tool_names": ["edit_file", "shell"],
            "tool_policy": "auto",
            "required_first_tool_names": [],
            "max_rounds": 8,
            "max_tool_calls": 12,
            "max_output_tokens": 2_000,
            "max_tool_result_tokens": 8_000,
            "max_context_tokens": 20_000,
        }
    )


def test_recovery_never_replays_an_interrupted_mutating_tool(tmp_path: Path):
    run_id = _running_chat(tmp_path, effect="mutating")

    with SessionLocal() as session:
        recover_interrupted_chat_runs(session)
        session.commit()
        run = session.get(ConversationRun, run_id)
        execution = session.scalar(
            select(ToolExecution).where(ToolExecution.run_id == run_id)
        )

        assert run.status == "failed"
        assert run.error == INTERRUPTED_MUTATION_ERROR
        assert execution.status == "error"
        assert execution.error == INTERRUPTED_MUTATION_ERROR


def test_recovery_does_not_replay_a_completed_mutation_without_a_new_checkpoint(
    tmp_path: Path,
):
    run_id = _running_chat(
        tmp_path,
        effect="mutating",
        execution_status="completed",
    )

    with SessionLocal() as session:
        recover_interrupted_chat_runs(session)
        session.commit()
        run = session.get(ConversationRun, run_id)

        assert run.status == "failed"
        assert session.scalar(
            select(ToolExecution).where(ToolExecution.run_id == run_id)
        )


def test_recovery_accepts_a_historical_mutation_covered_by_checkpoint(
    tmp_path: Path,
):
    checkpoint = _approval_checkpoint(["covered-patch"], "pending-command")
    run_id = _running_chat(
        tmp_path,
        effect="mutating",
        execution_status="completed",
        call_id="covered-patch",
        checkpoint_json=checkpoint,
    )

    with SessionLocal() as session:
        recover_interrupted_chat_runs(session)
        session.commit()
        run = session.get(ConversationRun, run_id)
        execution = session.scalar(
            select(ToolExecution).where(ToolExecution.run_id == run_id)
        )

        assert run.status == "queued"
        assert execution.status == "completed"


def test_recovery_rejects_a_mutation_started_after_the_checkpoint(
    tmp_path: Path,
):
    checkpoint = _approval_checkpoint(["covered-patch"], "new-command")
    run_id = _running_chat(
        tmp_path,
        effect="mutating",
        execution_status="running",
        call_id="new-command",
        checkpoint_json=checkpoint,
    )

    with SessionLocal() as session:
        recover_interrupted_chat_runs(session)
        session.commit()
        run = session.get(ConversationRun, run_id)

        assert run.status == "failed"
        assert run.error == INTERRUPTED_MUTATION_ERROR


def test_recovery_removes_a_completed_read_only_call_after_the_checkpoint(
    tmp_path: Path,
):
    checkpoint = _approval_checkpoint(["covered-patch"], "pending-command")
    run_id = _running_chat(
        tmp_path,
        effect="read_only",
        execution_status="completed",
        call_id="post-checkpoint-read",
        checkpoint_json=checkpoint,
    )

    with SessionLocal() as session:
        recover_interrupted_chat_runs(session)
        session.commit()
        run = session.get(ConversationRun, run_id)

        assert run.status == "queued"
        assert not session.scalar(
            select(ToolExecution).where(ToolExecution.run_id == run_id)
        )


def test_a_corrupt_checkpoint_fails_only_its_own_run(tmp_path: Path):
    bad_root = tmp_path / "bad"
    good_root = tmp_path / "good"
    bad_root.mkdir()
    good_root.mkdir()
    bad_run_id = _running_chat(
        bad_root,
        effect="read_only",
        checkpoint_json="{not-json",
    )
    good_run_id = _running_chat(good_root, effect="read_only")

    with SessionLocal() as session:
        recover_interrupted_chat_runs(session)
        session.commit()
        bad_run = session.get(ConversationRun, bad_run_id)
        good_run = session.get(ConversationRun, good_run_id)

        assert bad_run.status == "failed"
        assert "损坏的工具检查点" in bad_run.error
        assert good_run.status == "queued"


def test_recovery_can_restart_a_purely_read_only_chat(tmp_path: Path):
    run_id = _running_chat(tmp_path, effect="read_only")

    with SessionLocal() as session:
        recover_interrupted_chat_runs(session)
        session.commit()
        run = session.get(ConversationRun, run_id)

        assert run.status == "queued"
        assert not session.scalar(
            select(ToolExecution).where(ToolExecution.run_id == run_id)
        )


def test_recovery_does_not_misclassify_a_preflight_denial_as_a_side_effect(
    tmp_path: Path,
):
    run_id = _running_chat(
        tmp_path,
        effect="mutating",
        execution_status="error",
        side_effect_started=False,
    )

    with SessionLocal() as session:
        recover_interrupted_chat_runs(session)
        session.commit()
        run = session.get(ConversationRun, run_id)

        assert run.status == "queued"
        assert not session.scalar(
            select(ToolExecution).where(ToolExecution.run_id == run_id)
        )


def test_restart_atomically_finishes_a_pending_cancellation(tmp_path: Path):
    run_id = _running_chat(tmp_path, effect="mutating")
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        run.status = "canceling"
        session.commit()

    with SessionLocal() as session:
        recover_canceling_runs(session)
        session.commit()
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id)
        execution = session.scalar(
            select(ToolExecution).where(ToolExecution.run_id == run_id)
        )

        assert run.status == "canceled"
        assert assistant.status == "canceled"
        assert execution.status == "canceled"


@pytest.mark.asyncio
async def test_cancel_without_a_registered_task_still_closes_database_state(
    tmp_path: Path, monkeypatch
):
    run_id = _running_chat(tmp_path, effect="mutating")
    monkeypatch.setattr(
        "app.features.chat.api.runs.run_read",
        lambda _session, run: run.status,
    )

    with SessionLocal() as session:
        status = await cancel_run(run_id, session)
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id)
        execution = session.scalar(
            select(ToolExecution).where(ToolExecution.run_id == run_id)
        )

        assert status == "canceled"
        assert run.status == "canceled"
        assert assistant.status == "canceled"
        assert execution.status == "canceled"


@pytest.mark.asyncio
async def test_dispatcher_cancellation_atomically_closes_run_and_tool(
    tmp_path: Path, monkeypatch
):
    run_id = _running_chat(tmp_path, effect="mutating")
    started = asyncio.Event()

    async def blocked_chat(_run_id: str) -> None:
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("app.features.chat.runs.dispatcher.process_chat_run", blocked_chat)
    task = asyncio.create_task(process_conversation_run(run_id))
    await started.wait()
    task.cancel()
    await task

    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id)
        execution = session.scalar(
            select(ToolExecution).where(ToolExecution.run_id == run_id)
        )
        assert run.status == "canceled"
        assert assistant.status == "canceled"
        assert execution.status == "canceled"


@pytest.mark.asyncio
async def test_worker_cancellation_reaches_command_process_tree(tmp_path: Path, monkeypatch):
    marker = tmp_path / "child-finished"
    child = (
        "import time; from pathlib import Path; time.sleep(0.8); "
        f"Path({str(marker)!r}).write_text('alive')"
    )
    parent = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(10)"
    )
    started = asyncio.Event()

    async def command_run(_run_id: str) -> None:
        started.set()
        await CommandExecutor().run(
            CommandRequest((sys.executable, "-c", parent), tmp_path)
        )

    monkeypatch.setattr("app.background.worker.process_conversation_run", command_run)
    worker = JobWorker()
    await worker.run_supervisor.start()
    assert worker.run_supervisor.launch("cancel-command") is True
    await started.wait()
    await asyncio.sleep(0.15)
    assert worker.cancel_conversation_run("cancel-command") is True
    await worker.run_supervisor.wait_for_idle()
    await asyncio.sleep(0.9)

    assert not marker.exists()
    assert worker.run_supervisor.active_run_ids == ()
