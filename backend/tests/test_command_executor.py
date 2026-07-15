import asyncio
import sys
from pathlib import Path

import pytest

from app.runtime.execution.command_executor import CommandExecutor, CommandRequest


def python_request(root: Path, source: str, **kwargs) -> CommandRequest:
    return CommandRequest((sys.executable, "-c", source), root, **kwargs)


@pytest.mark.asyncio
async def test_command_executor_returns_nonzero_and_caps_combined_output(tmp_path: Path):
    result = await CommandExecutor().run(
        python_request(
            tmp_path,
            "import sys; print('x' * 5000); print('y' * 5000, file=sys.stderr); sys.exit(7)",
            max_output_bytes=2048,
        )
    )

    assert result.exit_code == 7
    assert len(result.stdout.encode()) + len(result.stderr.encode()) <= 2048
    assert result.truncated is True
    assert result.timed_out is False


@pytest.mark.asyncio
async def test_timeout_terminates_the_entire_process_tree(tmp_path: Path):
    marker = tmp_path / "child-finished"
    child = (
        "import time; from pathlib import Path; time.sleep(0.8); "
        f"Path({str(marker)!r}).write_text('alive')"
    )
    parent = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(10)"
    )
    result = await CommandExecutor().run(
        python_request(tmp_path, parent, timeout_seconds=0.15)
    )
    await asyncio.sleep(0.9)

    assert result.timed_out is True
    assert not marker.exists()


@pytest.mark.asyncio
async def test_cancellation_terminates_the_entire_process_tree(tmp_path: Path):
    marker = tmp_path / "child-finished"
    child = (
        "import time; from pathlib import Path; time.sleep(0.8); "
        f"Path({str(marker)!r}).write_text('alive')"
    )
    parent = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(10)"
    )
    task = asyncio.create_task(CommandExecutor().run(python_request(tmp_path, parent)))
    await asyncio.sleep(0.15)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.9)

    assert not marker.exists()


@pytest.mark.asyncio
async def test_exclusive_commands_share_the_workspace_lock(tmp_path: Path):
    request = python_request(
        tmp_path,
        "import time; time.sleep(0.25)",
        exclusive=True,
        lock_root=tmp_path,
    )
    loop = asyncio.get_running_loop()
    started = loop.time()
    await asyncio.gather(CommandExecutor().run(request), CommandExecutor().run(request))

    assert loop.time() - started >= 0.45
