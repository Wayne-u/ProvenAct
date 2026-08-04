import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.features.chat.context.models import ContextArtifact
from app.features.chat.runs.models import ConversationRun, RunEvent, ToolExecution
from app.features.projects.models import Project
from app.features.tasks.model_updates import (
    acknowledge_task_notifications,
    task_boundary_inputs,
)
from app.features.tasks.models import RuntimeTask
from app.features.tasks.observations import TaskWatchPolicy
from app.features.tasks.output import task_output_path
from app.features.tasks.registry import TaskCompletion, task_registry
from app.features.tasks.tool_sync import sync_terminal_shell_call
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, ModelProfile
from app.runtime.context import stable_prefix_hash
from app.runtime.tools.artifacts import tool_log_artifact_path
from app.runtime.tools.state import ToolLoopState
from tests.context_test_utils import activate_conversation, message_pair


def _runs(count: int) -> list[str]:
    init_database()
    token = uuid4().hex
    with SessionLocal.begin() as session:
        profile = ModelProfile(
            name=f"task-notification-{token}",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.test/v1",
            model="test-model",
        )
        project = Project(
            name=f"task-notification-{token}",
            root_path=f"C:/task-notification-{token}",
            root_key=f"c:/task-notification-{token}",
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(
            project_id=project.id,
            chat_profile_id=profile.id,
        )
        activate_conversation(session, conversation)
        run_ids = []
        for index in range(count):
            user, assistant = message_pair(
                conversation,
                f"task {index}",
                assistant_content="done",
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
                workspace_root=project.root_path,
                status="succeeded",
            )
            session.add(run)
            session.flush()
            run_ids.append(run.id)
        return run_ids


def _terminal_task(run_id: str) -> str:
    with SessionLocal.begin() as session:
        task = RuntimeTask(
            run_id=run_id,
            call_id=f"task-{uuid4().hex}",
            kind="shell_join",
            status="failed",
            execution_plan_json=json.dumps(
                {"shell_plan": {"display_command": "pytest -q", "cwd": "C:/work"}}
            ),
            result_json=json.dumps(
                {"exit_code": 1, "stderr_tail": "one test failed", "elapsed_ms": 42}
            ),
            error="Shell 命令退出码为 1",
        )
        session.add(task)
        session.flush()
        return task.id


@pytest.mark.asyncio
async def test_terminal_task_syncs_output_to_original_shell_execution():
    run_id = _runs(1)[0]
    call_id = f"shell-sync-{uuid4().hex}"
    with SessionLocal.begin() as session:
        execution = ToolExecution(
            run_id=run_id,
            call_id=call_id,
            tool_name="shell",
            status="completed",
            result_json=json.dumps(
                {
                    "display_name": "运行 Shell 命令",
                    "summary": "Shell 命令仍在运行",
                    "fields": [],
                    "data": {"status": "running"},
                }
            ),
        )
        session.add(execution)
        session.flush()
        execution_id = execution.id

    output_path = task_output_path(run_id, call_id)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    async def work(_task_id):
        output_path.write_text("build complete\n", encoding="utf-8")
        return TaskCompletion(
            "succeeded",
            {
                "exit_code": 0,
                "elapsed_ms": 2500,
                "artifact_path": tool_log_artifact_path(run_id, call_id),
            },
        )

    task_id = task_registry.submit(run_id, call_id, "shell_join", {}, work)
    result = await task_registry.read(run_id, task_id, wait_seconds=2)

    assert result["status"] == "succeeded"
    with SessionLocal() as session:
        execution = session.get(ToolExecution, execution_id)
        payload = json.loads(execution.result_json)
        artifact = session.scalar(
            select(ContextArtifact).where(
                ContextArtifact.storage_key == tool_log_artifact_path(run_id, call_id)
            )
        )
        event = session.scalar(
            select(RunEvent).where(
                RunEvent.tool_execution_id == execution_id,
                RunEvent.event_type == "runtime_task_finished",
            )
        )
        assert execution.elapsed_ms == 2500
        assert payload["summary"] == "Shell 命令退出码 0"
        assert payload["artifact_path"] == tool_log_artifact_path(run_id, call_id)
        assert payload["data"]["task_id"] == task_id
        assert artifact is not None
        assert event is not None
        assert event.detail == "Shell 命令退出码 0"

    with SessionLocal.begin() as session:
        execution = session.get(ToolExecution, execution_id)
        execution.result_json = json.dumps(
            {"display_name": "运行 Shell 命令", "summary": "Shell 命令仍在运行"}
        )
        session.add(
            RunEvent(
                run_id=run_id,
                event_type="tool_finished",
                title="运行 Shell 命令",
                tool_execution_id=execution_id,
            )
        )

    sync_terminal_shell_call(run_id, call_id)

    with SessionLocal() as session:
        execution = session.get(ToolExecution, execution_id)
        latest = session.scalar(
            select(RunEvent)
            .where(RunEvent.tool_execution_id == execution_id)
            .order_by(RunEvent.id.desc())
        )
        assert json.loads(execution.result_json)["summary"] == "Shell 命令退出码 0"
        assert latest.event_type == "runtime_task_finished"


@pytest.mark.asyncio
async def test_terminal_task_crosses_run_boundary_without_changing_static_prefix():
    owner_run, current_run = _runs(2)
    task_id = _terminal_task(owner_run)
    with SessionLocal.begin() as session:
        session.get(ConversationRun, current_run).status = "running"
    initial = [
        {"role": "system", "content": "stable instructions"},
        {"role": "user", "content": "continue"},
    ]
    state = ToolLoopState(initial)
    prefix_hash = stable_prefix_hash(initial, [])

    batch = await task_boundary_inputs(current_run, state)

    assert len(batch.messages) == 1
    assert "pytest -q" in batch.messages[0]["content"]
    assert "one test failed" in batch.messages[0]["content"]
    assert stable_prefix_hash(state.initial_messages, []) == prefix_hash
    await acknowledge_task_notifications(current_run, batch.task_ids)
    with SessionLocal() as session:
        task = session.get(RuntimeTask, task_id)
        event = session.scalar(
            select(RunEvent).where(
                RunEvent.run_id == current_run,
                RunEvent.event_type == "runtime_task_delivered",
            )
        )
        assert task.notification_run_id == current_run
        assert task.notification_consumed_at is not None
        assert event is not None
    assert (await task_boundary_inputs(current_run, state)).messages == []


@pytest.mark.asyncio
async def test_terminal_task_is_not_consumed_when_target_run_ends_before_ack():
    owner_run, raced_run, next_run = _runs(3)
    task_id = _terminal_task(owner_run)
    with SessionLocal.begin() as session:
        session.get(ConversationRun, raced_run).status = "running"
    batch = await task_boundary_inputs(raced_run, ToolLoopState([]))
    with SessionLocal.begin() as session:
        session.get(ConversationRun, raced_run).status = "canceled"
    await acknowledge_task_notifications(raced_run, batch.task_ids)
    with SessionLocal() as session:
        assert session.get(RuntimeTask, task_id).notification_consumed_at is None
    with SessionLocal.begin() as session:
        session.get(ConversationRun, next_run).status = "running"

    retry = await task_boundary_inputs(next_run, ToolLoopState([]))

    assert retry.task_ids == (task_id,)
    assert len(retry.messages) == 1


@pytest.mark.asyncio
async def test_selected_output_event_crosses_dynamic_boundary_once():
    run_id = _runs(1)[0]
    await task_registry.start()
    release = asyncio.Event()

    async def work(_task_id):
        await release.wait()
        return TaskCompletion("succeeded", {})

    call_id = f"observed-{uuid4().hex}"
    task_id = task_registry.submit(run_id, call_id, "shell_join", {}, work)
    task_registry.watch(
        run_id,
        task_id,
        TaskWatchPolicy(milestone_terms=("checkpoint saved",)),
        cursor=0,
    )
    path = task_output_path(run_id, call_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"checkpoint saved\nvalidation continues\n")
    with SessionLocal.begin() as session:
        session.get(ConversationRun, run_id).status = "running"
    await task_registry.observe_output(task_id, "stdout", "checkpoint saved")

    initial = [{"role": "system", "content": "stable instructions"}]
    state = ToolLoopState(initial)
    prefix_hash = stable_prefix_hash(initial, [])
    batch = await task_boundary_inputs(run_id, state)

    assert len(batch.messages) == 1
    assert "runtime_task_observation" in batch.messages[0]["content"]
    assert "checkpoint saved" in batch.messages[0]["content"]
    assert "validation continues" in batch.messages[0]["content"]
    assert stable_prefix_hash(state.initial_messages, []) == prefix_hash
    assert batch.observation_ids

    await acknowledge_task_notifications(
        run_id,
        batch.task_ids,
        batch.observation_ids,
    )
    assert task_registry.pending_observations(run_id) == ()
    assert (await task_boundary_inputs(run_id, state)).messages == []

    release.set()
    await task_registry.read(run_id, task_id, wait_seconds=1)
