from __future__ import annotations

import asyncio
import locale
import os
from contextlib import asynccontextmanager
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from weakref import WeakKeyDictionary

from app.core.config import get_settings
from ..workspace.paths import Workspace, WorkspacePathError
from .command_executor import CommandExecutor, CommandRequest
from .powershell_analyzer import powershell_path, verify_shell_plan
from .shell_models import ShellPlan


ShellOutputSink = Callable[[str, bytes], Awaitable[None]]
MAX_MODEL_OUTPUT_LINES = 2_000
_PROCESS_GATES: WeakKeyDictionary[
    asyncio.AbstractEventLoop,
    tuple[int, asyncio.Semaphore],
] = WeakKeyDictionary()
_DETACHED_GATES: WeakKeyDictionary[
    asyncio.AbstractEventLoop,
    tuple[int, asyncio.Semaphore],
] = WeakKeyDictionary()


@asynccontextmanager
async def shell_process_slot(*, detached: bool = False):
    loop = asyncio.get_running_loop()
    settings = get_settings()
    limit = settings.shell_process_parallelism
    configured = _PROCESS_GATES.get(loop)
    if configured is None or configured[0] != limit:
        configured = (limit, asyncio.Semaphore(limit))
        _PROCESS_GATES[loop] = configured
    if not detached:
        async with configured[1]:
            yield
        return
    detached_limit = settings.shell_detached_parallelism
    detached_gate = _DETACHED_GATES.get(loop)
    if detached_gate is None or detached_gate[0] != detached_limit:
        detached_gate = (detached_limit, asyncio.Semaphore(detached_limit))
        _DETACHED_GATES[loop] = detached_gate
    async with detached_gate[1]:
        async with configured[1]:
            yield


@dataclass(frozen=True)
class ShellExecutionResult:
    command: str
    cwd: str
    exit_code: int
    stdout_tail: str
    stderr_tail: str
    elapsed_ms: int
    timed_out: bool
    truncated: bool


def _bounded_lines(stdout: str, stderr: str) -> tuple[str, str, bool]:
    streams = [stdout.splitlines(keepends=True), stderr.splitlines(keepends=True)]
    total = sum(len(lines) for lines in streams)
    if total <= MAX_MODEL_OUTPUT_LINES:
        return stdout, stderr, False
    stdout_limit = min(
        len(streams[0]),
        round(MAX_MODEL_OUTPUT_LINES * len(streams[0]) / total),
    )
    stderr_limit = MAX_MODEL_OUTPUT_LINES - stdout_limit
    if stderr_limit > len(streams[1]):
        stdout_limit += stderr_limit - len(streams[1])
        stderr_limit = len(streams[1])
    bounded = []
    for lines, limit in zip(streams, (stdout_limit, stderr_limit), strict=True):
        if len(lines) <= limit:
            bounded.append("".join(lines))
            continue
        data_limit = max(0, limit - 1)
        head_limit = data_limit // 2
        tail_limit = data_limit - head_limit
        omitted = len(lines) - head_limit - tail_limit
        bounded.append(
            "".join(
                [
                    *lines[:head_limit],
                    f"... {omitted} lines omitted ...\n",
                    *(lines[-tail_limit:] if tail_limit else []),
                ]
            )
        )
    return bounded[0], bounded[1], True


class PowerShellExecutor:
    async def run_user_command(
        self,
        workspace: Workspace,
        command: str,
        *,
        output_sink: ShellOutputSink | None = None,
        max_output_bytes: int = 2 * 1024 * 1024,
    ) -> ShellExecutionResult:
        command = command.strip()
        if not command:
            raise ValueError("Shell 命令不能为空")
        if len(command) > 100_000:
            raise ValueError("Shell 命令超过 100000 字符")
        return await self._execute(
            powershell_path(workspace),
            workspace.root,
            command,
            command,
            timeout_seconds=None,
            output_sink=output_sink,
            max_output_bytes=max_output_bytes,
            inherit_environment=True,
            workspace_root=workspace.root,
        )

    async def run(
        self,
        workspace: Workspace,
        plan: ShellPlan,
        *,
        timeout_seconds: float | None,
        output_sink: ShellOutputSink | None = None,
        max_output_bytes: int = 50 * 1024,
        detached: bool = False,
        spawn_observer: Callable[[int], None] | None = None,
    ) -> ShellExecutionResult:
        if not verify_shell_plan(plan):
            raise ValueError("Shell plan 校验失败")
        expected_shell = powershell_path(workspace)
        planned_shell = Path(plan.shell_path)
        if os.path.normcase(str(expected_shell)) != os.path.normcase(str(planned_shell)):
            raise ValueError("PowerShell 可执行文件在分析后发生变化")
        planned_cwd = Path(plan.cwd).expanduser()
        if planned_cwd.is_absolute():
            try:
                cwd = planned_cwd.resolve(strict=True)
            except OSError as exc:
                raise ValueError("Shell cwd 不存在或不可访问") from exc
            approved = any(
                path.external
                and not path.write
                and os.path.normcase(path.resolved) == os.path.normcase(cwd.as_posix())
                for path in plan.paths
            )
            if not approved:
                raise ValueError("Shell 外部 cwd 缺少已验证的路径计划")
        else:
            try:
                cwd = workspace.resolve(plan.cwd)
            except WorkspacePathError as exc:
                raise ValueError(str(exc)) from exc
        if not cwd.is_dir():
            raise ValueError("Shell cwd 不是目录")
        return await self._execute(
            expected_shell,
            cwd,
            plan.command,
            plan.display_command or plan.command,
            timeout_seconds=timeout_seconds,
            output_sink=output_sink,
            max_output_bytes=max_output_bytes,
            detached=detached,
            spawn_observer=spawn_observer,
            workspace_root=workspace.root,
        )

    async def _execute(
        self,
        shell: Path,
        cwd: Path,
        command: str,
        display_command: str,
        *,
        timeout_seconds: float | None,
        output_sink: ShellOutputSink | None,
        max_output_bytes: int,
        detached: bool = False,
        spawn_observer: Callable[[int], None] | None = None,
        inherit_environment: bool = False,
        workspace_root: Path,
    ) -> ShellExecutionResult:
        async with shell_process_slot(detached=detached):
            result = await CommandExecutor().run(
                CommandRequest(
                    (
                        str(shell),
                        "-NoLogo",
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        command,
                    ),
                    cwd,
                    timeout_seconds=timeout_seconds,
                    max_output_bytes=max_output_bytes,
                    output_sink=output_sink,
                    spawn_observer=spawn_observer,
                    native_output_encoding=(locale.getencoding() if os.name == "nt" else "utf-8"),
                    inherit_environment=inherit_environment,
                    environment={"PROVENACT_WORKSPACE_ROOT": str(workspace_root)},
                )
            )
        stdout, stderr, line_truncated = _bounded_lines(result.stdout, result.stderr)
        return ShellExecutionResult(
            display_command,
            str(cwd),
            result.exit_code,
            stdout,
            stderr,
            result.elapsed_ms,
            result.timed_out,
            result.truncated or line_truncated,
        )
