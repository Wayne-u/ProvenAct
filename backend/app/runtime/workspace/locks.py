from __future__ import annotations

import asyncio
import os
import threading
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from app.runtime.tools.execution_profile import ToolAccessMode, ToolExecutionProfile


_guard = threading.Lock()


def _path_key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path.resolve(strict=False))))


@dataclass
class _PathWriter:
    task: asyncio.Task[object]
    depth: int = 1


@dataclass
class _LockState:
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    workspace_readers: dict[asyncio.Task[object], int] = field(default_factory=dict)
    workspace_writer: asyncio.Task[object] | None = None
    workspace_writer_depth: int = 0
    path_readers: dict[str, dict[asyncio.Task[object], int]] = field(
        default_factory=dict
    )
    path_writers: dict[str, _PathWriter] = field(default_factory=dict)
    waiting_workspace_writers: int = 0
    waiting_path_writers: Counter[str] = field(default_factory=Counter)
    shell_starter: asyncio.Task[object] | None = None
    shell_starter_depth: int = 0
    users: int = 0


_locks: dict[str, _LockState] = {}


def _workspace_key(root: Path) -> str:
    return _path_key(root.resolve(strict=True))


def _retain(root: Path) -> tuple[str, _LockState, asyncio.Task[object]]:
    task = asyncio.current_task()
    if task is None:
        raise RuntimeError("工作区锁必须在 asyncio task 中使用")
    key = _workspace_key(root)
    with _guard:
        state = _locks.setdefault(key, _LockState())
        state.users += 1
    return key, state, task


def _release(key: str, state: _LockState) -> None:
    with _guard:
        state.users -= 1
        if state.users == 0 and _locks.get(key) is state:
            del _locks[key]


def _task_has_path_lock(state: _LockState, task: asyncio.Task[object]) -> bool:
    if any(writer.task is task for writer in state.path_writers.values()):
        return True
    return any(task in readers for readers in state.path_readers.values())


def _has_other_path_writer(
    state: _LockState,
    task: asyncio.Task[object],
    paths: tuple[str, ...] | None = None,
) -> bool:
    writers = (
        (state.path_writers.get(path) for path in paths)
        if paths is not None
        else state.path_writers.values()
    )
    return any(writer is not None and writer.task is not task for writer in writers)


def _has_other_path_reader(
    state: _LockState,
    task: asyncio.Task[object],
    paths: tuple[str, ...] | None = None,
) -> bool:
    readers = (
        (state.path_readers.get(path, {}) for path in paths)
        if paths is not None
        else state.path_readers.values()
    )
    return any(any(owner is not task for owner in owners) for owners in readers)


def _has_other_workspace_reader(
    state: _LockState,
    task: asyncio.Task[object],
) -> bool:
    return any(owner is not task for owner in state.workspace_readers)


async def _acquire_workspace_read(
    state: _LockState,
    task: asyncio.Task[object],
) -> None:
    if (
        task not in state.workspace_readers
        and state.workspace_writer is not task
        and _task_has_path_lock(state, task)
    ):
        raise RuntimeError("路径锁不能升级为工作区共享锁")
    reentrant = task in state.workspace_readers or state.workspace_writer is task
    await state.condition.wait_for(
        lambda: (
            (state.workspace_writer is None or state.workspace_writer is task)
            and not _has_other_path_writer(state, task)
            and (
                reentrant
                or (
                    state.waiting_workspace_writers == 0
                    and not state.waiting_path_writers
                )
            )
        )
    )
    state.workspace_readers[task] = state.workspace_readers.get(task, 0) + 1


async def _acquire_workspace_write(
    state: _LockState,
    task: asyncio.Task[object],
) -> None:
    if state.workspace_writer is task:
        state.workspace_writer_depth += 1
        return
    if task in state.workspace_readers or _task_has_path_lock(state, task):
        raise RuntimeError("读取或路径锁不能升级为工作区独占锁")
    state.waiting_workspace_writers += 1
    try:
        await state.condition.wait_for(
            lambda: (
                state.workspace_writer is None
                and not state.workspace_readers
                and not state.path_writers
                and not state.path_readers
            )
        )
    finally:
        state.waiting_workspace_writers -= 1
    state.workspace_writer = task
    state.workspace_writer_depth = 1


async def _acquire_path_read(
    state: _LockState,
    task: asyncio.Task[object],
    paths: tuple[str, ...],
) -> None:
    reentrant = state.workspace_writer is task or all(
        task in state.path_readers.get(path, {})
        or (
            (writer := state.path_writers.get(path)) is not None
            and writer.task is task
        )
        for path in paths
    )
    await state.condition.wait_for(
        lambda: (
            (state.workspace_writer is None or state.workspace_writer is task)
            and not _has_other_path_writer(state, task, paths)
            and (
                reentrant
                or (
                    state.waiting_workspace_writers == 0
                    and not any(state.waiting_path_writers[path] for path in paths)
                )
            )
        )
    )
    for path in paths:
        readers = state.path_readers.setdefault(path, {})
        readers[task] = readers.get(task, 0) + 1


async def _acquire_path_write(
    state: _LockState,
    task: asyncio.Task[object],
    paths: tuple[str, ...],
) -> None:
    if task in state.workspace_readers:
        raise RuntimeError("工作区共享锁不能升级为路径写锁")
    if any(task in state.path_readers.get(path, {}) for path in paths):
        raise RuntimeError("路径共享锁不能升级为路径写锁")
    for path in paths:
        state.waiting_path_writers[path] += 1
    try:
        await state.condition.wait_for(
            lambda: (
                (state.workspace_writer is None or state.workspace_writer is task)
                and not _has_other_workspace_reader(state, task)
                and not _has_other_path_writer(state, task, paths)
                and not _has_other_path_reader(state, task, paths)
                and (
                    state.waiting_workspace_writers == 0
                    or state.workspace_writer is task
                )
            )
        )
    finally:
        for path in paths:
            state.waiting_path_writers[path] -= 1
            if not state.waiting_path_writers[path]:
                del state.waiting_path_writers[path]
    for path in paths:
        writer = state.path_writers.get(path)
        if writer is None:
            state.path_writers[path] = _PathWriter(task)
        else:
            writer.depth += 1


async def _acquire(
    state: _LockState,
    task: asyncio.Task[object],
    mode: ToolAccessMode,
    paths: tuple[str, ...],
) -> None:
    if mode == "workspace_read":
        await _acquire_workspace_read(state, task)
    elif mode == "workspace_write":
        await _acquire_workspace_write(state, task)
    elif mode == "path_read":
        await _acquire_path_read(state, task, paths)
    elif mode == "path_write":
        await _acquire_path_write(state, task, paths)
    else:
        raise ValueError(f"未知工作区访问模式：{mode}")


def _release_workspace_read(
    state: _LockState,
    task: asyncio.Task[object],
) -> None:
    depth = state.workspace_readers[task] - 1
    if depth:
        state.workspace_readers[task] = depth
    else:
        del state.workspace_readers[task]


def _release_workspace_write(
    state: _LockState,
    task: asyncio.Task[object],
) -> None:
    if state.workspace_writer is not task:
        raise RuntimeError("工作区独占锁所有者不匹配")
    state.workspace_writer_depth -= 1
    if not state.workspace_writer_depth:
        state.workspace_writer = None


def _release_path_read(
    state: _LockState,
    task: asyncio.Task[object],
    paths: tuple[str, ...],
) -> None:
    for path in paths:
        readers = state.path_readers[path]
        depth = readers[task] - 1
        if depth:
            readers[task] = depth
        else:
            del readers[task]
        if not readers:
            del state.path_readers[path]


def _release_path_write(
    state: _LockState,
    task: asyncio.Task[object],
    paths: tuple[str, ...],
) -> None:
    for path in paths:
        writer = state.path_writers[path]
        if writer.task is not task:
            raise RuntimeError("路径写锁所有者不匹配")
        writer.depth -= 1
        if not writer.depth:
            del state.path_writers[path]


def _release_access(
    state: _LockState,
    task: asyncio.Task[object],
    mode: ToolAccessMode,
    paths: tuple[str, ...],
) -> None:
    if mode == "workspace_read":
        _release_workspace_read(state, task)
    elif mode == "workspace_write":
        _release_workspace_write(state, task)
    elif mode == "path_read":
        _release_path_read(state, task, paths)
    elif mode == "path_write":
        _release_path_write(state, task, paths)


@asynccontextmanager
async def workspace_access_lock(
    profile: ToolExecutionProfile,
) -> AsyncIterator[None]:
    if profile.access == "none":
        yield
        return
    if profile.workspace_root is None:
        raise ValueError("工作区访问计划缺少根目录")
    paths = profile.normalized_paths
    key, state, task = _retain(profile.workspace_root)
    try:
        async with state.condition:
            await _acquire(state, task, profile.access, paths)
        try:
            yield
        finally:
            async with state.condition:
                _release_access(state, task, profile.access, paths)
                state.condition.notify_all()
    finally:
        _release(key, state)


@asynccontextmanager
async def workspace_shell_start_lock(root: Path) -> AsyncIterator[None]:
    key, state, task = _retain(root)
    try:
        async with state.condition:
            await state.condition.wait_for(
                lambda: state.shell_starter in {None, task}
            )
            state.shell_starter = task
            state.shell_starter_depth += 1
        try:
            yield
        finally:
            async with state.condition:
                if state.shell_starter is not task:
                    raise RuntimeError("Shell 启动锁所有者不匹配")
                state.shell_starter_depth -= 1
                if not state.shell_starter_depth:
                    state.shell_starter = None
                    state.condition.notify_all()
    finally:
        _release(key, state)


@asynccontextmanager
async def workspace_read_lock(root: Path) -> AsyncIterator[None]:
    async with workspace_access_lock(
        ToolExecutionProfile(access="workspace_read", workspace_root=root)
    ):
        yield


@asynccontextmanager
async def workspace_lock(root: Path) -> AsyncIterator[None]:
    async with workspace_access_lock(
        ToolExecutionProfile(
            effect="mutating",
            access="workspace_write",
            workspace_root=root,
            batchable=False,
        )
    ):
        yield
