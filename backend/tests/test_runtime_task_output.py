from pathlib import Path
import asyncio
from uuid import uuid4

import pytest

from app.features.tasks.output import (
    read_output_delta,
    read_output_window,
    task_output_path,
)
from app.features.tasks.registry import TaskCompletion, task_registry
from app.features.tasks.observations import TaskWatchPolicy
from app.features.tools.shell_tasks import (
    TaskStatusInput,
    TaskWatchInput,
    shell_task_tools,
    task_status,
)
from app.features.chat.runs.run_transition import run_after_tool
from app.runtime.tools.contracts import InvokedTool, ToolContext, ToolResult
from app.runtime.tools.artifacts import delete_run_artifacts
from app.runtime.tools.state import ToolLoopState
from tests.runtime_task_test_utils import conversation_runs
from app.features.chat.runs.models import ConversationRun
from app.features.tasks.registry import TaskRegistry
from app.persistence.database import SessionLocal


def test_task_watch_canonicalizes_duplicate_terms_and_prefers_urgent():
    watch = TaskWatchInput(
        milestone_terms=(" done. ", "error", "Error"),
        urgent_terms=("ERROR", "fatal", "Fatal"),
    )

    assert watch.milestone_terms == ("done.",)
    assert watch.urgent_terms == ("error", "fatal")


def test_task_status_audit_displays_selected_watch_policy():
    spec = next(tool for tool in shell_task_tools() if tool.name == "task_status")
    task_id = str(uuid4())
    fields = spec.format_parameters(
        TaskStatusInput(
            task_id=task_id,
            action="wait",
            cursor=128,
            watch=TaskWatchInput(
                milestone_terms=("release_ok", "verdict"),
                urgent_terms=("fatal",),
                min_interval_seconds=60,
                silence_seconds=240,
            ),
        )
    )

    assert [(field.label, field.value) for field in fields] == [
        ("任务", task_id),
        ("动作", "等待任务"),
        ("游标", "128"),
        ("里程碑关键词", ["release_ok", "verdict"]),
        ("紧急关键词", ["fatal"]),
        ("最小观察间隔", "60 秒"),
        ("静默唤醒", "240 秒"),
    ]


def test_output_delta_uses_byte_cursor_and_reports_omission(tmp_path: Path):
    path = tmp_path / "task.log"
    path.write_bytes("开始\nalpha\nbeta\n".encode())

    first = read_output_delta(path, cursor=0, max_bytes=8)
    assert first.end == path.stat().st_size
    assert first.omitted_bytes > 0
    assert first.content.endswith("beta\n")

    path.write_bytes("开始\nalpha\nbeta\ngamma\n".encode())
    second = read_output_delta(path, cursor=first.end, max_bytes=32)
    assert second.content == "gamma\n"
    assert second.omitted_bytes == 0


def test_output_delta_rejects_cursor_beyond_current_output(tmp_path: Path):
    path = tmp_path / "task.log"
    path.write_bytes(b"done")

    with pytest.raises(ValueError, match="游标"):
        read_output_delta(path, cursor=5, max_bytes=32)


def test_output_window_keeps_existing_tail_contract(tmp_path: Path):
    path = tmp_path / "task.log"
    path.write_bytes(b"0123456789")

    output = read_output_window(path, before=8, max_bytes=4)
    assert (output.content, output.start, output.end, output.total_bytes) == (
        "4567",
        4,
        8,
        10,
    )


@pytest.mark.asyncio
async def test_task_status_reads_incremental_output_and_requests_terminal_wait():
    run_id = conversation_runs()[0]
    await task_registry.start()
    release = asyncio.Event()

    async def work(_task_id):
        await release.wait()
        return TaskCompletion("succeeded", {"exit_code": 0})

    call_id = f"status-{uuid4().hex}"
    task_id = task_registry.submit(
        run_id,
        call_id,
        "shell_join",
        {"kind": "test"},
        work,
    )
    path = task_output_path(run_id, call_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"first\n")
    for _ in range(100):
        state = await task_registry.read(run_id, task_id)
        if state["started_at"]:
            break
        await asyncio.sleep(0.01)
    assert state["started_at"]

    inspected = await task_status(
        ToolContext(run_id),
        TaskStatusInput(task_id=task_id, action="inspect", cursor=0),
    )
    assert inspected.data["output_delta"] == "first\n"
    assert inspected.data["output_cursor"] == len("first\n")
    assert inspected.data["wait_requested"] is False

    path.write_bytes(b"first\nsecond\n")
    waiting = await task_status(
        ToolContext(run_id),
        TaskStatusInput(
            task_id=task_id,
            action="wait",
            cursor=inspected.data["output_cursor"],
            watch=TaskWatchInput(milestone_terms=("second",)),
        ),
    )
    assert waiting.data["output_delta"] == "second\n"
    assert waiting.data["wait_requested"] is True
    assert waiting.data["observation_reason"] == "selective_wait"
    assert waiting.data["elapsed_seconds"] >= 0

    release.set()
    await task_registry.read(run_id, task_id, wait_seconds=2)
    finished = await task_status(
        ToolContext(run_id),
        TaskStatusInput(task_id=task_id, cursor=waiting.data["output_cursor"]),
    )
    assert finished.data["status"] == "succeeded"
    assert finished.data["observation_reason"] == "terminal"
    assert finished.data["elapsed_seconds"] >= 0
    delete_run_artifacts(run_id)


def test_task_wait_requests_tool_loop_transition_without_touching_skill_state():
    invoked = InvokedTool(
        "task_status",
        "查看后台任务",
        [],
        ToolResult({"wait_requested": True}, "等待任务"),
    )

    transition = run_after_tool("unused")(
        invoked,
        ToolLoopState([]),
        {},
        {},
        4096,
    )

    assert transition is not None
    assert transition.detail == "task_wait_requested"


@pytest.mark.asyncio
async def test_urgent_output_requeues_waiting_run_once():
    run_id = conversation_runs()[0]
    registry = TaskRegistry()
    release = asyncio.Event()

    async def work(_task_id):
        await release.wait()
        return TaskCompletion("succeeded", {})

    task_id = registry.submit(run_id, "urgent-output", "shell_join", {}, work)
    assert registry.watch(
        run_id,
        task_id,
        TaskWatchPolicy(urgent_terms=("fatal",)),
        cursor=0,
    )
    with SessionLocal.begin() as session:
        run = session.get(ConversationRun, run_id)
        run.status = "waiting_task"
        run.stage = "waiting_task"

    await registry.observe_output(task_id, "stderr", "FATAL: compiler stopped")
    observations = registry.pending_observations(run_id)
    assert len(observations) == 1
    assert observations[0].reason == "urgent"
    assert observations[0].matched_term == "fatal"
    with SessionLocal() as session:
        assert session.get(ConversationRun, run_id).status == "queued"

    await registry.observe_output(task_id, "stderr", "fatal again")
    assert registry.pending_observations(run_id) == observations
    registry.acknowledge_observations((observations[0].id,))
    assert registry.pending_observations(run_id) == ()
    release.set()
    await registry.read(run_id, task_id, wait_seconds=1)


@pytest.mark.asyncio
async def test_milestone_respects_cooldown_then_wakes_without_polling():
    run_id = conversation_runs()[0]
    registry = TaskRegistry()
    release = asyncio.Event()

    async def work(_task_id):
        await release.wait()
        return TaskCompletion("succeeded", {})

    task_id = registry.submit(run_id, "milestone-output", "shell_join", {}, work)
    registry.watch(
        run_id,
        task_id,
        TaskWatchPolicy(urgent_terms=("first",)),
        cursor=0,
    )
    await registry.observe_output(task_id, "stdout", "first")
    first = registry.pending_observations(run_id)
    registry.acknowledge_observations((first[0].id,))
    registry.watch(
        run_id,
        task_id,
        TaskWatchPolicy(
            milestone_terms=("epoch complete",),
            min_interval_seconds=0.03,
        ),
        cursor=0,
    )

    await registry.observe_output(task_id, "stdout", "epoch complete")
    assert registry.pending_observations(run_id) == ()
    await asyncio.sleep(0.05)
    assert registry.pending_observations(run_id)[0].reason == "milestone"

    release.set()
    await registry.read(run_id, task_id, wait_seconds=1)


@pytest.mark.asyncio
async def test_silence_policy_wakes_once_without_output():
    run_id = conversation_runs()[0]
    registry = TaskRegistry()
    release = asyncio.Event()

    async def work(_task_id):
        await release.wait()
        return TaskCompletion("succeeded", {})

    task_id = registry.submit(run_id, "silent-output", "shell_join", {}, work)
    registry.watch(
        run_id,
        task_id,
        TaskWatchPolicy(silence_seconds=0.03),
        cursor=0,
    )
    await asyncio.sleep(0.05)
    assert registry.pending_observations(run_id)[0].reason == "silence"

    release.set()
    await registry.read(run_id, task_id, wait_seconds=1)


def test_task_watch_requires_wait_action_and_a_real_condition():
    with pytest.raises(ValueError, match="wait"):
        TaskStatusInput.model_validate(
            {
                "task_id": "0" * 36,
                "action": "inspect",
                "watch": {"urgent_terms": ["fatal"]},
            }
        )
    with pytest.raises(ValueError, match="至少"):
        TaskStatusInput.model_validate(
            {"task_id": "0" * 36, "action": "wait", "watch": {}}
        )
