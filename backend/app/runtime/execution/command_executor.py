from __future__ import annotations

import asyncio
import os
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from ..workspace.locks import workspace_lock


@dataclass(frozen=True)
class CommandRequest:
    argv: tuple[str, ...]
    cwd: Path
    timeout_seconds: float = 30
    max_output_bytes: int = 2 * 1024 * 1024
    exclusive: bool = False
    lock_root: Path | None = None

    def __post_init__(self) -> None:
        if not self.argv or not self.argv[0].strip():
            raise ValueError("命令 argv 不能为空")
        if not 0 < self.timeout_seconds <= 600:
            raise ValueError("命令超时必须大于 0 且不超过 600 秒")
        if self.max_output_bytes < 1024:
            raise ValueError("命令输出上限过小")
        if any("\x00" in value for value in self.argv):
            raise ValueError("命令 argv 包含空字符")


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    exit_code: int
    stdout: str
    stderr: str
    elapsed_ms: int
    timed_out: bool
    truncated: bool


def _clean_environment() -> dict[str, str]:
    allowed = {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "HOME",
        "USERPROFILE",
        "COMSPEC",
    }
    environment = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    environment.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    return environment


class _OutputBudget:
    def __init__(self, limit: int) -> None:
        self.remaining = limit
        self.lock = asyncio.Lock()

    async def take(self, chunk: bytes) -> tuple[bytes, bool]:
        async with self.lock:
            kept = chunk[: self.remaining]
            self.remaining -= len(kept)
            return kept, len(kept) < len(chunk)


async def _read_stream(
    stream: asyncio.StreamReader | None,
    budget: _OutputBudget,
) -> tuple[bytes, bool]:
    if stream is None:
        return b"", False
    chunks: list[bytes] = []
    truncated = False
    while chunk := await stream.read(64 * 1024):
        kept, chunk_truncated = await budget.take(chunk)
        if kept:
            chunks.append(kept)
        truncated = truncated or chunk_truncated
    return b"".join(chunks), truncated


async def _kill_process_tree(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    if sys.platform == "win32":
        system_root = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
        taskkill = system_root / "System32" / "taskkill.exe"
        killer = await asyncio.create_subprocess_exec(
            str(taskkill),
            "/PID",
            str(process.pid),
            "/T",
            "/F",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await killer.wait()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.returncode is None:
        process.kill()
    await process.wait()


class CommandExecutor:
    async def run(self, request: CommandRequest) -> CommandResult:
        cwd = request.cwd.resolve(strict=True)
        if not cwd.is_dir():
            raise ValueError("命令工作目录不存在")
        if request.exclusive:
            async with workspace_lock(request.lock_root or cwd):
                return await self._run(request, cwd)
        return await self._run(request, cwd)

    async def _run(self, request: CommandRequest, cwd: Path) -> CommandResult:
        options = {
            "cwd": cwd,
            "env": _clean_environment(),
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if sys.platform == "win32":
            options["creationflags"] = 0x00000200
        else:
            options["start_new_session"] = True
        started = time.perf_counter()
        process = await asyncio.create_subprocess_exec(*request.argv, **options)
        output_budget = _OutputBudget(request.max_output_bytes)
        stdout_task = asyncio.create_task(_read_stream(process.stdout, output_budget))
        stderr_task = asyncio.create_task(_read_stream(process.stderr, output_budget))
        timed_out = False
        try:
            await asyncio.wait_for(process.wait(), timeout=request.timeout_seconds)
        except TimeoutError:
            timed_out = True
            await _kill_process_tree(process)
        except asyncio.CancelledError:
            await _kill_process_tree(process)
            raise
        stdout, stdout_truncated = await stdout_task
        stderr, stderr_truncated = await stderr_task
        return CommandResult(
            request.argv,
            process.returncode if process.returncode is not None else -1,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
            int((time.perf_counter() - started) * 1000),
            timed_out,
            stdout_truncated or stderr_truncated,
        )
