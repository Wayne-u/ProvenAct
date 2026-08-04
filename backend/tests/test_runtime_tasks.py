import asyncio
import json
import shutil
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.features.chat.runs.models import (
    ConversationRun,
    ToolExecution,
    WorkspacePatch,
)
from app.features.chat.runs.run_transition import TASK_WAIT_DETAIL
from app.features.chat.runs.service import _park_run_for_join_tasks
from app.features.chat.workspace.mutations import WorkspaceMutationRecorder
from app.features.tasks.models import RuntimeTask
from app.features.tasks.observations import TaskWatchPolicy
from app.features.tasks.registry import TaskCompletion, TaskRegistry, task_registry
from app.features.tools.shell_tasks import start_join_shell_task, start_shell_task
from app.features.tools.shell import shell_tool
from app.persistence.database import SessionLocal
from app.runtime.execution.powershell_analyzer import PowerShellAnalyzer
from app.runtime.execution.shell_executor import ShellExecutionResult
from app.runtime.tools.artifacts import delete_run_artifacts
from app.runtime.tools.contracts import ToolContext, ToolRegistry
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import ToolLoopOutcome, ToolLoopState
from app.runtime.workspace.paths import Workspace
from app.runtime.workspace.locks import workspace_lock
from tests.runtime_task_test_utils import conversation_runs as _conversation_runs


@pytest.mark.asyncio
async def test_runtime_task_persists_completion_and_allows_same_conversation():
    owner_run, later_run = _conversation_runs(2)
    registry = TaskRegistry()
    release = asyncio.Event()

    async def work(_task_id):
        await release.wait()
        return TaskCompletion("succeeded", {"exit_code": 0, "stdout_tail": "done"})

    task_id = registry.submit(
        owner_run,
        "background-call",
        "shell",
        {"kind": "test"},
        work,
    )
    running = await registry.read(later_run, task_id)
    assert running["status"] in {"queued", "running"}

    release.set()
    completed = await registry.read(later_run, task_id, wait_seconds=1)
    assert completed["status"] == "succeeded"
    assert completed["result"]["stdout_tail"] == "done"


@pytest.mark.asyncio
async def test_join_task_parks_run_and_requeues_after_completion():
    run_id = _conversation_runs()[0]
    registry = task_registry
    await registry.start()
    release = asyncio.Event()

    async def work(_task_id):
        await release.wait()
        return TaskCompletion("succeeded", {"exit_code": 0})

    with SessionLocal.begin() as session:
        run = session.get(ConversationRun, run_id)
        run.status = "running"
        run.stage = "chatting"

    task_id = registry.submit(
        run_id,
        "join-call",
        "shell_join",
        {"kind": "test"},
        work,
    )
    state = ToolLoopState([], tool_calls_used=1)
    outcome = ToolLoopOutcome(state, "premature answer", [])
    tool_session = SimpleNamespace(
        checkpoint_json=lambda current: json.dumps(
            {
                "state": current.to_dict(),
                "tool_names": [],
                "tool_policy": "auto",
                "required_first_tool_names": [],
                "max_rounds": 8,
                "max_tool_calls": 8,
                "max_output_tokens": 1024,
                "max_tool_result_tokens": 1024,
                "max_context_tokens": 4096,
            }
        )
    )

    assert _park_run_for_join_tasks(run_id, tool_session, outcome) is True
    with SessionLocal() as session:
        waiting = session.get(ConversationRun, run_id)
        assert waiting.status == "waiting_task"
        assert waiting.tool_checkpoint_json != "{}"

    release.set()
    completed = await registry.read(run_id, task_id, wait_seconds=2)
    assert completed["status"] == "succeeded"
    with SessionLocal() as session:
        resumed = session.get(ConversationRun, run_id)
        assert resumed.status == "queued"
        assert resumed.tool_checkpoint_json != "{}"


@pytest.mark.asyncio
async def test_join_completion_before_waiting_transition_is_rechecked():
    run_id = _conversation_runs()[0]
    registry = TaskRegistry()

    async def work(_task_id):
        return TaskCompletion("succeeded", {})

    task_id = registry.submit(
        run_id,
        "fast-join-call",
        "shell_join",
        {"kind": "test"},
        work,
    )
    completed = await registry.read(run_id, task_id, wait_seconds=2)
    assert completed["status"] == "succeeded"
    with SessionLocal.begin() as session:
        run = session.get(ConversationRun, run_id)
        run.status = "waiting_task"

    assert registry.requeue_waiting_run_if_ready(run_id) is True
    with SessionLocal() as session:
        assert session.get(ConversationRun, run_id).status == "queued"


def test_explicit_wait_requeues_when_task_finishes_before_park():
    run_id = _conversation_runs()[0]
    with SessionLocal.begin() as session:
        run = session.get(ConversationRun, run_id)
        run.status = "running"
        run.stage = "chatting"
    state = ToolLoopState([], tool_calls_used=1)
    outcome = ToolLoopOutcome(
        state,
        "",
        [],
        stop_reason="policy_stop",
        stop_detail=TASK_WAIT_DETAIL,
    )
    tool_session = SimpleNamespace(
        checkpoint_json=lambda current: json.dumps(
            {
                "state": current.to_dict(),
                "tool_names": [],
                "tool_policy": "auto",
                "max_rounds": 8,
                "max_tool_calls": 8,
                "max_output_tokens": 1024,
                "max_tool_result_tokens": 1024,
                "max_context_tokens": 4096,
            }
        )
    )

    assert _park_run_for_join_tasks(run_id, tool_session, outcome) is True
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        assert run.status == "queued"
        assert run.tool_checkpoint_json != "{}"


@pytest.mark.asyncio
async def test_canceling_waiting_run_cancels_join_without_requeue():
    run_id = _conversation_runs()[0]
    registry = TaskRegistry()

    async def work(_task_id):
        await asyncio.Event().wait()
        return TaskCompletion("succeeded", {})

    task_id = registry.submit(
        run_id,
        "canceled-join-call",
        "shell_join",
        {"kind": "test"},
        work,
    )
    with SessionLocal.begin() as session:
        run = session.get(ConversationRun, run_id)
        run.status = "canceled"
        run.stage = "canceled"

    await registry.cancel_join_tasks(run_id)

    with SessionLocal() as session:
        assert session.get(RuntimeTask, task_id).status == "canceled"
        assert session.get(ConversationRun, run_id).status == "canceled"


@pytest.mark.asyncio
async def test_runtime_task_cancel_and_restart_are_terminal():
    run_id = _conversation_runs()[0]
    registry = TaskRegistry()
    blocked = asyncio.Event()

    async def work(_task_id):
        await blocked.wait()
        return TaskCompletion("succeeded", {})

    task_id = registry.submit(
        run_id,
        "cancel-call",
        "shell",
        {"kind": "test"},
        work,
    )
    canceled = await registry.cancel(run_id, task_id)
    assert canceled["status"] == "canceled"

    with SessionLocal.begin() as session:
        interrupted = RuntimeTask(
            run_id=run_id,
            call_id="restart-call",
            kind="shell",
            status="running",
        )
        execution = ToolExecution(
            run_id=run_id,
            call_id="restart-call",
            tool_name="shell",
            status="completed",
            result_json=json.dumps({"summary": "Shell 命令仍在运行"}),
        )
        session.add_all([interrupted, execution])
        session.flush()
        interrupted_id = interrupted.id
        execution_id = execution.id

    await registry.start()
    with SessionLocal() as session:
        recovered = session.scalar(
            select(RuntimeTask).where(RuntimeTask.id == interrupted_id)
        )
        assert recovered.status == "interrupted"
        assert "服务重启" in recovered.error
        synced = session.get(ToolExecution, execution_id)
        assert synced.status == "error"
        assert "服务重启" in json.loads(synced.result_json)["summary"]


@pytest.mark.asyncio
async def test_runtime_task_is_hidden_from_other_conversations():
    owner_run, other_run = _conversation_runs(2, separate_conversations=True)
    registry = TaskRegistry()

    async def work(_task_id):
        return TaskCompletion("succeeded", {})

    task_id = registry.submit(
        owner_run,
        "private-call",
        "shell",
        {"kind": "test"},
        work,
    )

    with pytest.raises(ToolFailure) as error:
        await registry.read(other_run, task_id, wait_seconds=1)

    assert error.value.code == "TASK_NOT_FOUND"
    await registry.read(owner_run, task_id, wait_seconds=1)


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell 7 is required")
@pytest.mark.asyncio
async def test_detached_shell_is_excluded_from_run_mutation_audit(tmp_path):
    run_id = _conversation_runs()[0]
    await task_registry.start()
    call_id = "background-shell-call"
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(
        workspace,
        "Set-Content result.txt 'done'; Write-Output 'background done'",
    )
    with SessionLocal.begin() as session:
        execution = ToolExecution(
            run_id=run_id,
            call_id=call_id,
            tool_name="shell",
            effect="mutating",
            side_effect_started=True,
            status="completed",
        )
        session.add(execution)
        session.flush()
        execution_id = execution.id

    try:
        task_id = await start_shell_task(
            workspace,
            ToolContext(run_id, call_id=call_id),
            plan,
            30,
        )
        completed = await task_registry.read(run_id, task_id, wait_seconds=10)

        assert completed["status"] == "succeeded"
        assert completed["result"]["shell_version"] == plan.shell_version
        assert "background done" in completed["result"]["stdout_tail"]
        assert (tmp_path / "result.txt").read_text(encoding="utf-8").strip() == "done"
        with SessionLocal() as session:
            patches = session.scalars(
                select(WorkspacePatch).where(
                    WorkspacePatch.tool_execution_id == execution_id
                )
            ).all()
            task = session.get(RuntimeTask, task_id)
        assert patches == []
        assert task.kind == "detached_service"
        persisted_plan = json.loads(task.execution_plan_json)
        assert persisted_plan["shell_plan"]["plan_sha256"] == plan.plan_sha256
        assert persisted_plan["effect"] == "mutating"
        assert persisted_plan["access"] == "workspace_write"
        assert persisted_plan["detached"] is True
    finally:
        delete_run_artifacts([run_id])


@pytest.mark.asyncio
async def test_detached_shell_releases_workspace_lock_after_spawn(
    monkeypatch,
    tmp_path,
):
    run_id = _conversation_runs()[0]
    await task_registry.start()
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(workspace, "Get-ChildItem")
    started = asyncio.Event()
    release = asyncio.Event()
    writer_acquired = asyncio.Event()

    async def controlled_run(_executor, _workspace, current_plan, **_kwargs):
        _kwargs["spawn_observer"](12345)
        started.set()
        await release.wait()
        return ShellExecutionResult(
            current_plan.command,
            str(_workspace.root),
            0,
            "",
            "",
            1,
            False,
            False,
        )

    monkeypatch.setattr(
        "app.features.tools.shell_tasks.PowerShellExecutor.run",
        controlled_run,
    )
    task_id = await start_shell_task(
        workspace,
        ToolContext(run_id, call_id="background-read-lock"),
        plan,
        30,
    )

    async def acquire_writer():
        async with workspace_lock(workspace.root):
            writer_acquired.set()

    await asyncio.wait_for(started.wait(), timeout=2)
    writer = asyncio.create_task(acquire_writer())
    await asyncio.wait_for(writer, timeout=2)
    assert writer_acquired.is_set() is True
    release.set()
    completed = await task_registry.read(run_id, task_id, wait_seconds=2)

    assert completed["status"] == "succeeded"


@pytest.mark.asyncio
async def test_canceling_background_shell_releases_workspace_lock(
    monkeypatch,
    tmp_path,
):
    run_id = _conversation_runs()[0]
    await task_registry.start()
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(workspace, "Get-ChildItem")
    started = asyncio.Event()

    async def controlled_run(_executor, _workspace, current_plan, **_kwargs):
        _kwargs["spawn_observer"](12345)
        started.set()
        await asyncio.Event().wait()
        return ShellExecutionResult(
            current_plan.command,
            str(_workspace.root),
            0,
            "",
            "",
            1,
            False,
            False,
        )

    monkeypatch.setattr(
        "app.features.tools.shell_tasks.PowerShellExecutor.run",
        controlled_run,
    )
    task_id = await start_shell_task(
        workspace,
        ToolContext(run_id, call_id="background-read-cancel"),
        plan,
        30,
    )
    await asyncio.wait_for(started.wait(), timeout=2)

    canceled = await task_registry.cancel(run_id, task_id)
    async with asyncio.timeout(2):
        async with workspace_lock(workspace.root):
            pass

    assert canceled["status"] == "canceled"


@pytest.mark.asyncio
async def test_foreground_shell_yields_without_restarting_and_keeps_its_lock(
    monkeypatch,
    tmp_path,
):
    run_id = _conversation_runs()[0]
    await task_registry.start()
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(workspace, "Get-ChildItem")
    started = asyncio.Event()
    release = asyncio.Event()
    output_seen = asyncio.Event()
    finish = asyncio.Event()

    async def controlled_run(_executor, _workspace, current_plan, **kwargs):
        started.set()
        await release.wait()
        await asyncio.sleep(0.3)
        await kwargs["output_sink"]("stdout", b"MILESTONE reached\n")
        output_seen.set()
        await finish.wait()
        return ShellExecutionResult(
            current_plan.command,
            str(_workspace.root),
            0,
            "same-process",
            "",
            50,
            False,
            False,
        )

    monkeypatch.setattr(
        "app.features.tools.shell_tasks.PowerShellExecutor.run",
        controlled_run,
    )
    monkeypatch.setattr(
        "app.features.tools.shell_tasks.get_settings",
        lambda: type("Settings", (), {"shell_foreground_yield_seconds": 0.01})(),
    )

    task_id, state = await start_join_shell_task(
        workspace,
        ToolContext(run_id, call_id="foreground-yield"),
        plan,
        None,
    )

    assert started.is_set() is True
    assert task_id
    assert state["status"] in {"queued", "running"}
    assert task_registry.watch(
        run_id,
        task_id,
        TaskWatchPolicy(urgent_terms=("milestone",)),
        cursor=0,
    )
    writer_acquired = asyncio.Event()

    async def acquire_writer():
        async with workspace_lock(workspace.root):
            writer_acquired.set()

    writer = asyncio.create_task(acquire_writer())
    await asyncio.sleep(0.05)
    assert writer_acquired.is_set() is False
    release.set()
    await asyncio.wait_for(output_seen.wait(), timeout=2)
    observations = task_registry.pending_observations(run_id)
    assert observations[0].reason == "urgent"
    task_registry.acknowledge_observations((observations[0].id,))
    finish.set()
    completed = await task_registry.read(run_id, task_id, wait_seconds=2)
    await asyncio.wait_for(writer, timeout=2)

    assert completed["status"] == "succeeded"
    assert completed["result"]["stdout_tail"] == "same-process"


@pytest.mark.asyncio
async def test_yielded_mutating_shell_has_one_handler_owned_audit(
    monkeypatch,
    tmp_path,
):
    run_id = _conversation_runs()[0]
    await task_registry.start()
    workspace = Workspace.open(str(tmp_path))
    call_id = "yielded-mutation"
    command = "Set-Content result.txt done"
    plan = await PowerShellAnalyzer().analyze(workspace, command)
    recorder = WorkspaceMutationRecorder(workspace)
    with SessionLocal.begin() as session:
        execution = ToolExecution(
            run_id=run_id,
            call_id=call_id,
            tool_name="shell",
            effect="mutating",
            side_effect_started=True,
            status="running",
        )
        session.add(execution)
        session.flush()
        execution_id = execution.id
    release = asyncio.Event()

    async def controlled_run(_executor, current_workspace, current_plan, **_kwargs):
        await release.wait()
        (current_workspace.root / "result.txt").write_text("done", encoding="utf-8")
        return ShellExecutionResult(
            current_plan.command,
            str(current_workspace.root),
            0,
            "",
            "",
            50,
            False,
            False,
        )

    monkeypatch.setattr(
        "app.features.tools.shell_tasks.PowerShellExecutor.run",
        controlled_run,
    )
    monkeypatch.setattr(
        "app.features.tools.shell_tasks.get_settings",
        lambda: type("Settings", (), {"shell_foreground_yield_seconds": 0.01})(),
    )
    runtime = ToolRuntime(
        ToolRegistry([shell_tool(workspace, recorder)]),
        mutation_recorder=recorder,
    )
    prepared = runtime.prepare("shell", {"command": command})
    invoked = await runtime.invoke(
        ToolContext(run_id),
        prepared,
        artifact_call_id=call_id,
        preflight_context={"shell_plan": plan.model_dump(mode="json")},
    )
    task_id = invoked.result.data["task_id"]
    release.set()
    completed = await task_registry.read(run_id, task_id, wait_seconds=2)

    with SessionLocal() as session:
        patches = list(
            session.scalars(
                select(WorkspacePatch).where(
                    WorkspacePatch.tool_execution_id == execution_id
                )
            )
        )
    assert completed["status"] == "succeeded"
    assert [patch.path for patch in patches] == ["result.txt"]
