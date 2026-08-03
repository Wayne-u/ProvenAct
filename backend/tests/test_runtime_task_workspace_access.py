import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest

from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.features.chat.workspace.mutations import WorkspaceMutationRecorder
from app.features.tasks.models import RuntimeTask
from app.features.tasks.registry import TaskRegistry, task_registry
from app.features.tools.shell import shell_tool
from app.features.tools.shell_tasks import start_join_shell_task
from app.persistence.database import SessionLocal
from app.runtime.execution.powershell_analyzer import PowerShellAnalyzer
from app.runtime.execution.shell_executor import ShellExecutionResult
from app.runtime.tools.contracts import ToolContext, ToolRegistry
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.execution_profile import (
    path_read_profile,
    path_write_profile,
    workspace_read_profile,
    workspace_write_profile,
)
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.workspace.locks import workspace_access_lock
from app.runtime.workspace.paths import Workspace
from tests.test_runtime_tasks import _conversation_runs


def _workspace_root(run_id: str) -> Path:
    with SessionLocal() as session:
        return Path(session.get(ConversationRun, run_id).workspace_root)


def test_active_writer_shell_only_rejects_another_writer_shell():
    run_id = _conversation_runs()[0]
    root = _workspace_root(run_id)
    task_id = str(uuid4())
    with SessionLocal.begin() as session:
        session.add(
            RuntimeTask(
                id=task_id,
                run_id=run_id,
                call_id="active-writer",
                kind="shell_join",
                status="running",
                execution_plan_json=json.dumps({"access": "workspace_write"}),
            )
        )

    for profile in (
        path_read_profile(root, root / "README.md"),
        path_write_profile(root, root / "README.md"),
        workspace_read_profile(root),
    ):
        TaskRegistry.guard_workspace_access(ToolContext(run_id), profile)
    with pytest.raises(ToolFailure) as failure:
        TaskRegistry.guard_workspace_access(
            ToolContext(run_id),
            workspace_write_profile(root),
        )

    assert failure.value.code == "WORKSPACE_BUSY"
    assert failure.value.details == {"task_ids": [task_id]}


def test_active_reader_shell_rejects_workspace_changes():
    run_id = _conversation_runs()[0]
    root = _workspace_root(run_id)
    with SessionLocal.begin() as session:
        session.add(
            RuntimeTask(
                run_id=run_id,
                call_id="active-reader",
                kind="shell_join",
                status="running",
                execution_plan_json=json.dumps({"access": "workspace_read"}),
            )
        )

    TaskRegistry.guard_workspace_access(
        ToolContext(run_id),
        path_read_profile(root, root / "source.py"),
    )
    with pytest.raises(ToolFailure) as failure:
        TaskRegistry.guard_workspace_access(
            ToolContext(run_id),
            path_write_profile(root, root / "source.py"),
        )
    assert failure.value.code == "WORKSPACE_BUSY"


@pytest.mark.asyncio
async def test_yielded_writer_shell_does_not_hold_the_workspace_lock(
    monkeypatch,
    tmp_path,
):
    run_id = _conversation_runs()[0]
    await task_registry.start()
    workspace = Workspace.open(str(tmp_path))
    call_id = "yielded-writer-access"
    plan = await PowerShellAnalyzer().analyze(
        workspace,
        "Set-Content generated.txt done",
    )
    with SessionLocal.begin() as session:
        session.add(
            ToolExecution(
                run_id=run_id,
                call_id=call_id,
                tool_name="shell",
                effect="mutating",
                side_effect_started=True,
                status="running",
            )
        )
    started = asyncio.Event()
    release = asyncio.Event()

    async def controlled_run(_executor, _workspace, current_plan, **_kwargs):
        started.set()
        await release.wait()
        return ShellExecutionResult(
            current_plan.command,
            str(_workspace.root),
            0,
            "done",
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
    task_id, _state = await start_join_shell_task(
        workspace,
        ToolContext(run_id, call_id=call_id),
        plan,
        None,
        WorkspaceMutationRecorder(workspace),
    )
    await asyncio.wait_for(started.wait(), timeout=2)

    async with asyncio.timeout(2):
        async with workspace_access_lock(
            path_write_profile(workspace.root, workspace.root / "README.md")
        ):
            pass
        async with workspace_access_lock(workspace_read_profile(workspace.root)):
            pass

    release.set()
    completed = await task_registry.read(run_id, task_id, wait_seconds=2)
    assert completed["status"] == "succeeded"


@pytest.mark.asyncio
async def test_concurrent_writer_shell_rechecks_after_start_gate(monkeypatch, tmp_path):
    run_id = _conversation_runs()[0]
    await task_registry.start()
    workspace = Workspace.open(str(tmp_path))
    with SessionLocal.begin() as session:
        session.get(ConversationRun, run_id).workspace_root = str(workspace.root)
    plan = await PowerShellAnalyzer().analyze(
        workspace,
        "Set-Content generated.txt done",
    )
    runtime = ToolRuntime(
        ToolRegistry([shell_tool(workspace)]),
        access_guard=task_registry.guard_workspace_access,
    )
    prepared = runtime.prepare("shell", {"command": plan.display_command})
    release = asyncio.Event()

    async def controlled_run(_executor, _workspace, current_plan, **_kwargs):
        await release.wait()
        return ShellExecutionResult(
            current_plan.command,
            str(_workspace.root),
            0,
            "done",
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

    outcomes = await asyncio.gather(
        *(
            runtime.invoke(
                ToolContext(run_id),
                prepared,
                artifact_call_id=f"writer-{index}",
                preflight_context={"shell_plan": plan.model_dump(mode="json")},
            )
            for index in range(2)
        ),
        return_exceptions=True,
    )

    failures = [item for item in outcomes if isinstance(item, ToolFailure)]
    completed = [item for item in outcomes if not isinstance(item, Exception)]
    assert len(failures) == 1
    assert failures[0].code == "WORKSPACE_BUSY"
    assert len(completed) == 1
    task_id = completed[0].result.data["task_id"]
    release.set()
    assert (await task_registry.read(run_id, task_id, wait_seconds=2))["status"] == "succeeded"
