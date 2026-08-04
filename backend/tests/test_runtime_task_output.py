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
from app.features.tools.shell_tasks import TaskStatusInput, task_status
from app.features.chat.runs.run_transition import run_after_tool
from app.runtime.tools.contracts import InvokedTool, ToolContext, ToolResult
from app.runtime.tools.artifacts import delete_run_artifacts
from app.runtime.tools.state import ToolLoopState
from tests.runtime_task_test_utils import conversation_runs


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
        ),
    )
    assert waiting.data["output_delta"] == "second\n"
    assert waiting.data["wait_requested"] is True
    assert waiting.data["observation_reason"] == "terminal_wait"

    release.set()
    await task_registry.read(run_id, task_id, wait_seconds=2)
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
    assert transition.detail == "模型选择等待 Shell 任务终态"
