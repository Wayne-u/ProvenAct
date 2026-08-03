from __future__ import annotations

import asyncio
import codecs
import os
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from ..workspace.locks import workspace_lock
from .process_tree import ProcessTree
from .trusted_programs import resolved_argv


OutputSink = Callable[[str, bytes], Awaitable[None]]
MAX_PENDING_TEXT_BYTES = 1024 * 1024


@dataclass(frozen=True)
class CommandRequest:
    argv: tuple[str, ...]
    cwd: Path
    timeout_seconds: float | None = 30
    max_output_bytes: int = 2 * 1024 * 1024
    exclusive: bool = False
    lock_root: Path | None = None
    stdin_bytes: bytes | None = None
    output_sink: OutputSink | None = None
    spawn_observer: Callable[[int], None] | None = None
    native_output_encoding: str = "utf-8"
    inherit_environment: bool = False
    environment: dict[str, str] | None = None

    def __post_init__(self) -> None:
        if not self.argv or not self.argv[0].strip():
            raise ValueError("命令 argv 不能为空")
        if self.timeout_seconds is not None and self.timeout_seconds <= 0:
            raise ValueError("命令超时必须大于 0；None 表示不限制进程总时长")
        if self.max_output_bytes < 1024:
            raise ValueError("命令输出上限过小")
        if any("\x00" in value for value in self.argv):
            raise ValueError("命令 argv 包含空字符")
        if self.stdin_bytes is not None and len(self.stdin_bytes) > 2 * 1024 * 1024:
            raise ValueError("命令 stdin 超过 2 MiB 上限")
        try:
            codecs.lookup(self.native_output_encoding)
        except LookupError as exc:
            raise ValueError("命令输出编码无效") from exc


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
        "LOCALAPPDATA",
        "APPDATA",
        "XDG_DATA_HOME",
        "DATA_DIR",
        "PRIVATE_STATE_DIR",
        "COMSPEC",
    }
    environment = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    environment.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    return environment


def _truncation_marker(omitted_bytes: int) -> bytes:
    return f"\n... {omitted_bytes} bytes omitted ...\n".encode("utf-8")


def _utf8_prefix(value: bytes, limit: int) -> bytes:
    return value[:limit].decode("utf-8", errors="ignore").encode("utf-8")


def _utf8_suffix(value: bytes, limit: int) -> bytes:
    return value[-limit:].decode("utf-8", errors="ignore").encode("utf-8") if limit else b""


class _OutputWindow:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.head_limit = limit // 2
        self.tail_limit = limit - self.head_limit
        self.heads = {"stdout": bytearray(), "stderr": bytearray()}
        self.tails = {"stdout": deque(), "stderr": deque()}
        self.tail_sizes = {"stdout": 0, "stderr": 0}
        self.seen = {"stdout": 0, "stderr": 0}
        self.lock = asyncio.Lock()

    async def append(self, stream_name: str, chunk: bytes) -> None:
        async with self.lock:
            self.seen[stream_name] += len(chunk)
            head = self.heads[stream_name]
            head_remaining = self.head_limit - len(head)
            if head_remaining:
                head.extend(chunk[:head_remaining])
                chunk = chunk[head_remaining:]
            if not chunk:
                return
            tail = self.tails[stream_name]
            tail.append(chunk)
            self.tail_sizes[stream_name] += len(chunk)
            while self.tail_sizes[stream_name] > self.tail_limit and tail:
                oldest = tail.popleft()
                overflow = self.tail_sizes[stream_name] - self.tail_limit
                if len(oldest) > overflow:
                    kept = oldest[overflow:]
                    tail.appendleft(kept)
                    self.tail_sizes[stream_name] -= overflow
                    break
                self.tail_sizes[stream_name] -= len(oldest)

    def _excerpt(self, stream_name: str, stream_limit: int) -> bytes:
        head = bytes(self.heads[stream_name])
        tail = b"".join(self.tails[stream_name])
        if self.seen[stream_name] <= stream_limit:
            return head + tail
        marker = _truncation_marker(self.seen[stream_name])
        prefix = b""
        suffix = b""
        for _ in range(3):
            data_budget = max(0, stream_limit - len(marker))
            prefix_budget = data_budget // 2
            prefix = _utf8_prefix(head, prefix_budget)
            suffix = _utf8_suffix(tail, data_budget - prefix_budget)
            updated = _truncation_marker(
                self.seen[stream_name] - len(prefix) - len(suffix)
            )
            if updated == marker:
                break
            marker = updated
        return prefix + marker + suffix

    def streams(self) -> tuple[bytes, bytes]:
        names = ("stdout", "stderr")
        sizes = [min(self.seen[name], self.limit) for name in names]
        if sum(sizes) <= self.limit:
            return tuple(self._excerpt(name, size) for name, size in zip(names, sizes, strict=True))
        reserves = [min(size, self.limit // 4) for size in sizes]
        remaining = self.limit - sum(reserves)
        extras = [
            size - reserve
            for size, reserve in zip(sizes, reserves, strict=True)
        ]
        extra_total = sum(extras)
        stdout_extra = round(remaining * extras[0] / extra_total) if extra_total else 0
        limits = [
            reserves[0] + stdout_extra,
            self.limit - reserves[0] - stdout_extra,
        ]
        bounded = [self._excerpt(name, limit) for name, limit in zip(names, limits, strict=True)]
        return bounded[0], bounded[1]

    @property
    def truncated(self) -> bool:
        return sum(self.seen.values()) > self.limit


class _TextOutputNormalizer:
    def __init__(self, native_encoding: str) -> None:
        self.native_encoding = codecs.lookup(native_encoding).name
        self.pending = bytearray()

    @staticmethod
    def _line_end(data: bytearray, start: int) -> int:
        for index in range(start, len(data)):
            if data[index] == 10:
                return index + 1
            if data[index] == 13:
                if index + 1 == len(data):
                    return -1
                return index + 2 if data[index + 1] == 10 else index + 1
        return -1

    def _normalize(self, value: bytes) -> bytes:
        try:
            value.decode("utf-8")
            return value
        except UnicodeDecodeError:
            return value.decode(self.native_encoding, errors="replace").encode("utf-8")

    def _normalize_partial(self, value: bytes) -> tuple[bytes, bytes]:
        for encoding in ("utf-8", self.native_encoding):
            decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
            try:
                text = decoder.decode(value, final=False)
            except UnicodeDecodeError:
                continue
            pending, _state = decoder.getstate()
            return text.encode("utf-8"), pending
        return (
            value.decode(self.native_encoding, errors="replace").encode("utf-8"),
            b"",
        )

    def feed(self, chunk: bytes, *, final: bool = False) -> bytes:
        if self.native_encoding == "utf-8":
            return chunk
        self.pending.extend(chunk)
        output = bytearray()
        start = 0
        while (end := self._line_end(self.pending, start)) >= 0:
            output.extend(self._normalize(bytes(self.pending[start:end])))
            start = end
        if start:
            del self.pending[:start]
        if len(self.pending) > MAX_PENDING_TEXT_BYTES:
            normalized, pending = self._normalize_partial(bytes(self.pending))
            output.extend(normalized)
            self.pending = bytearray(pending)
        if final and self.pending:
            output.extend(self._normalize(bytes(self.pending)))
            self.pending.clear()
        return bytes(output)


async def _read_stream(
    stream: asyncio.StreamReader | None,
    output: _OutputWindow,
    stream_name: str,
    output_sink: OutputSink | None,
    native_output_encoding: str,
) -> None:
    if stream is None:
        return
    normalizer = _TextOutputNormalizer(native_output_encoding)
    while chunk := await stream.read(64 * 1024):
        chunk = normalizer.feed(chunk)
        if not chunk:
            continue
        if output_sink:
            await output_sink(stream_name, chunk)
        await output.append(stream_name, chunk)
    final = normalizer.feed(b"", final=True)
    if output_sink and final:
        await output_sink(stream_name, final)
    if final:
        await output.append(stream_name, final)


async def _write_stdin(
    stream: asyncio.StreamWriter | None,
    content: bytes | None,
) -> None:
    if stream is None:
        return
    try:
        if content:
            stream.write(content)
            await stream.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        stream.close()
        try:
            await stream.wait_closed()
        except (BrokenPipeError, ConnectionResetError):
            pass


async def _claim_process(
    argv: tuple[str, ...],
    options: dict[str, object],
) -> tuple[asyncio.subprocess.Process, ProcessTree]:
    process = await asyncio.create_subprocess_exec(*argv, **options)
    try:
        return process, ProcessTree(process, suspended=sys.platform == "win32")
    except Exception:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()
        raise


async def _finish_shielded(task: asyncio.Task):
    """Wait for a cleanup-critical task even if cancellation is requested again."""
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                return task.result()


async def _terminate_and_close(process_tree: ProcessTree) -> None:
    try:
        await process_tree.terminate()
    finally:
        process_tree.close()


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
        argv = resolved_argv(request.argv, cwd)
        environment = dict(os.environ) if request.inherit_environment else _clean_environment()
        environment.update(request.environment or {})
        options = {
            "cwd": cwd,
            "env": environment,
            "stdin": (
                asyncio.subprocess.PIPE
                if request.stdin_bytes is not None
                else asyncio.subprocess.DEVNULL
            ),
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if sys.platform == "win32":
            options["creationflags"] = 0x00000200 | 0x00000004
        else:
            options["start_new_session"] = True
        started = time.perf_counter()
        spawn_task = asyncio.create_task(_claim_process(argv, options))
        try:
            process, process_tree = await asyncio.shield(spawn_task)
        except asyncio.CancelledError as canceled:
            process, process_tree = await _finish_shielded(spawn_task)
            cleanup_task = asyncio.create_task(_terminate_and_close(process_tree))
            await _finish_shielded(cleanup_task)
            raise canceled
        if request.spawn_observer:
            request.spawn_observer(process.pid)
        output_window = _OutputWindow(request.max_output_bytes)
        stdin_task = asyncio.create_task(_write_stdin(process.stdin, request.stdin_bytes))
        stdout_task = asyncio.create_task(
            _read_stream(
                process.stdout,
                output_window,
                "stdout",
                request.output_sink,
                request.native_output_encoding,
            )
        )
        stderr_task = asyncio.create_task(
            _read_stream(
                process.stderr,
                output_window,
                "stderr",
                request.output_sink,
                request.native_output_encoding,
            )
        )
        wait_task = asyncio.create_task(process.wait())
        timed_out = False
        try:
            tasks = {wait_task, stdin_task, stdout_task, stderr_task}
            done, pending = await asyncio.wait(
                tasks,
                timeout=request.timeout_seconds,
                return_when=asyncio.FIRST_EXCEPTION,
            )
            failure = next(
                (
                    task.exception()
                    for task in done
                    if not task.cancelled() and task.exception() is not None
                ),
                None,
            )
            if failure is not None:
                await process_tree.terminate()
            elif pending:
                timed_out = True
                await process_tree.terminate()
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            try:
                await process_tree.terminate()
            finally:
                stdout_task.cancel()
                stderr_task.cancel()
                stdin_task.cancel()
                wait_task.cancel()
                await asyncio.gather(
                    wait_task,
                    stdin_task,
                    stdout_task,
                    stderr_task,
                    return_exceptions=True,
                )
            raise
        except Exception:
            await process_tree.terminate()
            raise
        finally:
            process_tree.close()
        stdout, stderr = output_window.streams()
        return CommandResult(
            argv,
            process.returncode if process.returncode is not None else -1,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
            int((time.perf_counter() - started) * 1000),
            timed_out,
            output_window.truncated,
        )
