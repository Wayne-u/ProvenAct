"""Process-tree execution and cancellation integration."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from app.runtime.execution.command_executor import CommandExecutor, CommandRequest


def python_request(root: Path, source: str, **kwargs) -> CommandRequest:
    return CommandRequest((sys.executable, "-c", source), root, **kwargs)


@pytest.mark.asyncio
async def test_clean_environment_keeps_state_roots_but_not_secrets(
    tmp_path: Path, monkeypatch
):
    expected = {
        "LOCALAPPDATA": str(tmp_path / "local"),
        "DATA_DIR": str(tmp_path / "data"),
        "PRIVATE_STATE_DIR": str(tmp_path / "private"),
    }
    for name, value in expected.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PROVENACT_TEST_SECRET", "hidden")

    result = await CommandExecutor().run(
        python_request(
            tmp_path,
            "import json,os; print(json.dumps({k: os.environ.get(k) for k in "
            "('LOCALAPPDATA','DATA_DIR','PRIVATE_STATE_DIR','PROVENACT_TEST_SECRET')}))",
        )
    )

    assert json.loads(result.stdout) == {**expected, "PROVENACT_TEST_SECRET": None}


@pytest.mark.asyncio
async def test_command_executor_accepts_an_unbounded_process_lifetime(tmp_path: Path):
    result = await CommandExecutor().run(
        python_request(tmp_path, "print('complete')", timeout_seconds=None)
    )

    assert result.exit_code == 0
    assert result.stdout.strip() == "complete"
    assert result.timed_out is False


@pytest.mark.asyncio
async def test_bare_program_resolution_never_prefers_command_cwd(
    tmp_path: Path, monkeypatch
):
    program = Path(sys.executable).name
    shadow = tmp_path / program
    shadow.write_text("not an executable", encoding="utf-8")
    if os.name != "nt":
        shadow.chmod(0o755)
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent))

    result = await CommandExecutor().run(
        CommandRequest((program, "-c", "print('trusted-runtime')"), tmp_path)
    )

    assert result.exit_code == 0
    assert result.stdout.strip() == "trusted-runtime"
    assert Path(result.argv[0]).resolve() == Path(sys.executable).resolve()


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
    assert result.stdout
    assert result.stderr
    assert result.truncated is True
    assert result.timed_out is False


@pytest.mark.asyncio
async def test_command_executor_closes_stdin_and_streams_full_output_before_tail(
    tmp_path: Path,
):
    chunks: list[tuple[str, bytes]] = []

    async def output_sink(channel: str, chunk: bytes) -> None:
        chunks.append((channel, chunk))

    result = await CommandExecutor().run(
        python_request(
            tmp_path,
            "import sys; data=sys.stdin.buffer.read(); "
            "sys.stdout.buffer.write(data + b'x' * 5000)",
            stdin_bytes=b"prefix-",
            max_output_bytes=1024,
            output_sink=output_sink,
        )
    )

    streamed = b"".join(chunk for channel, chunk in chunks if channel == "stdout")
    assert streamed.startswith(b"prefix-")
    assert len(streamed) > len(result.stdout.encode("utf-8"))
    assert result.stdout.startswith("prefix-")
    assert "bytes omitted" in result.stdout
    assert result.stdout.endswith("x" * 100)
    assert result.truncated is True


@pytest.mark.asyncio
async def test_command_executor_normalizes_mixed_native_output_to_utf8(tmp_path: Path):
    chunks: list[bytes] = []

    async def output_sink(_channel: str, chunk: bytes) -> None:
        chunks.append(chunk)

    result = await CommandExecutor().run(
        python_request(
            tmp_path,
            "import sys; sys.stdout.buffer.write("
            "'PowerShell中文\\n'.encode('utf-8') + '原生中文\\n'.encode('gbk'))",
            output_sink=output_sink,
            native_output_encoding="cp936",
        )
    )

    expected = "PowerShell中文\n原生中文\n"
    assert result.stdout == expected
    assert b"".join(chunks).decode("utf-8") == expected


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
async def test_cancellation_during_spawn_cannot_escape_process_tree(
    tmp_path: Path,
    monkeypatch,
):
    marker = tmp_path / "spawn-race-child-finished"
    child = (
        "import time; from pathlib import Path; time.sleep(0.8); "
        f"Path({str(marker)!r}).write_text('alive')"
    )
    parent = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(10)"
    )
    real_spawn = asyncio.create_subprocess_exec
    process_created = asyncio.Event()

    async def delayed_spawn(*args, **kwargs):
        process = await real_spawn(*args, **kwargs)
        process_created.set()
        await asyncio.sleep(0.2)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed_spawn)
    task = asyncio.create_task(CommandExecutor().run(python_request(tmp_path, parent)))
    await asyncio.wait_for(process_created.wait(), 2)
    task.cancel()
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.9)

    assert not marker.exists()


@pytest.mark.asyncio
async def test_timeout_kills_child_after_parent_exits_and_child_holds_pipes(tmp_path: Path):
    marker = tmp_path / "orphan-finished"
    child = (
        "import time; from pathlib import Path; time.sleep(0.8); "
        f"Path({str(marker)!r}).write_text('alive')"
    )
    parent = (
        "import subprocess, sys; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}])"
    )

    result = await CommandExecutor().run(
        python_request(tmp_path, parent, timeout_seconds=0.15)
    )
    await asyncio.sleep(0.9)

    assert result.timed_out is True
    assert not marker.exists()


@pytest.mark.asyncio
async def test_cancel_kills_child_after_parent_exits_and_child_holds_pipes(tmp_path: Path):
    marker = tmp_path / "orphan-finished"
    child = (
        "import time; from pathlib import Path; time.sleep(0.8); "
        f"Path({str(marker)!r}).write_text('alive')"
    )
    parent = (
        "import subprocess, sys; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}])"
    )
    task = asyncio.create_task(CommandExecutor().run(python_request(tmp_path, parent)))
    await asyncio.sleep(0.15)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.9)

    assert not marker.exists()


@pytest.mark.asyncio
async def test_normal_return_kills_background_child_that_closed_output_pipes(
    tmp_path: Path,
):
    marker = tmp_path / "detached-finished"
    child = (
        "import time; from pathlib import Path; time.sleep(0.8); "
        f"Path({str(marker)!r}).write_text('alive')"
    )
    parent = (
        "import subprocess, sys, time; time.sleep(0.1); "
        "subprocess.Popen([sys.executable, '-c', "
        f"{child!r}], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, "
        "stderr=subprocess.DEVNULL, close_fds=True)"
    )

    result = await CommandExecutor().run(
        python_request(tmp_path, parent, timeout_seconds=2)
    )
    await asyncio.sleep(0.9)

    assert result.exit_code == 0
    assert result.timed_out is False
    assert not marker.exists()


@pytest.mark.asyncio
async def test_cancellation_closes_both_output_readers_after_process_exit(
    tmp_path: Path, monkeypatch
):
    readers_started = asyncio.Event()
    release_readers = asyncio.Event()
    started = 0
    canceled = 0

    async def blocked_reader(
        _stream,
        _tail,
        _stream_name,
        _output_sink,
        _native_output_encoding,
    ):
        nonlocal started, canceled
        started += 1
        if started == 2:
            readers_started.set()
        try:
            await release_readers.wait()
        except asyncio.CancelledError:
            canceled += 1
            raise
        return b"", False

    monkeypatch.setattr(
        "app.runtime.execution.command_executor._read_stream",
        blocked_reader,
    )
    task = asyncio.create_task(
        CommandExecutor().run(python_request(tmp_path, "print('done')"))
    )
    await asyncio.wait_for(readers_started.wait(), 1)
    await asyncio.sleep(0.1)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert canceled == 2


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
