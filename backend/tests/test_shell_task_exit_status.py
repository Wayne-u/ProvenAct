import pytest

from app.features.tasks.registry import task_registry
from app.features.tools.shell_tasks import start_join_shell_task, start_shell_task
from app.runtime.execution.powershell_analyzer import PowerShellAnalyzer
from app.runtime.execution.shell_executor import ShellExecutionResult
from app.runtime.tools.contracts import ToolContext
from app.runtime.workspace.paths import Workspace
from tests.test_runtime_tasks import _conversation_runs


async def _nonzero_result(_executor, _workspace, plan, **kwargs):
    if observer := kwargs.get("spawn_observer"):
        observer(12345)
    return ShellExecutionResult(
        plan.command,
        str(_workspace.root),
        7,
        "",
        "command failed",
        10,
        False,
        False,
    )


@pytest.mark.asyncio
async def test_detached_shell_nonzero_exit_is_failed(monkeypatch, tmp_path):
    run_id = _conversation_runs()[0]
    await task_registry.start()
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(workspace, "Get-ChildItem")
    monkeypatch.setattr(
        "app.features.tools.shell_tasks.PowerShellExecutor.run",
        _nonzero_result,
    )

    task_id = await start_shell_task(
        workspace,
        ToolContext(run_id, call_id="nonzero-detached"),
        plan,
        30,
    )
    completed = await task_registry.read(run_id, task_id, wait_seconds=2)

    assert completed["status"] == "failed"
    assert completed["error"] == "Shell 命令退出码为 7"


@pytest.mark.asyncio
async def test_join_shell_nonzero_exit_is_failed(monkeypatch, tmp_path):
    run_id = _conversation_runs()[0]
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(workspace, "Get-ChildItem")
    monkeypatch.setattr(
        "app.features.tools.shell_tasks.PowerShellExecutor.run",
        _nonzero_result,
    )

    task_id, completed = await start_join_shell_task(
        workspace,
        ToolContext(run_id, call_id="nonzero-join"),
        plan,
        30,
    )

    assert task_id == ""
    assert completed["status"] == "failed"
    assert completed["error"] == "Shell 命令退出码为 7"
