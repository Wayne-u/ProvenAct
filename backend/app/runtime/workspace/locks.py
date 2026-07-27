from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path


_guard = threading.Lock()


@dataclass
class _LockState:
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    readers: dict[asyncio.Task[object], int] = field(default_factory=dict)
    writer: asyncio.Task[object] | None = None
    writer_depth: int = 0
    waiting_writers: int = 0
    users: int = 0


_locks: dict[str, _LockState] = {}


def _key(root: Path) -> str:
    return str(root.resolve(strict=True)).casefold()


def _retain(root: Path) -> tuple[str, _LockState, asyncio.Task[object]]:
    task = asyncio.current_task()
    if task is None:
        raise RuntimeError("工作区锁必须在 asyncio task 中使用")
    key = _key(root)
    with _guard:
        state = _locks.setdefault(key, _LockState())
        state.users += 1
    return key, state, task


def _release(key: str, state: _LockState) -> None:
    with _guard:
        state.users -= 1
        if state.users == 0 and _locks.get(key) is state:
            del _locks[key]


@asynccontextmanager
async def workspace_read_lock(root: Path) -> AsyncIterator[None]:
    key, state, task = _retain(root)
    try:
        async with state.condition:
            if state.writer is not task and task not in state.readers:
                await state.condition.wait_for(
                    lambda: state.writer is None and state.waiting_writers == 0
                )
            state.readers[task] = state.readers.get(task, 0) + 1
        try:
            yield
        finally:
            async with state.condition:
                depth = state.readers[task] - 1
                if depth:
                    state.readers[task] = depth
                else:
                    del state.readers[task]
                state.condition.notify_all()
    finally:
        _release(key, state)


@asynccontextmanager
async def workspace_lock(root: Path) -> AsyncIterator[None]:
    key, state, task = _retain(root)
    try:
        async with state.condition:
            if state.writer is task:
                state.writer_depth += 1
            else:
                if task in state.readers:
                    raise RuntimeError("工作区共享锁不能升级为独占锁")
                state.waiting_writers += 1
                try:
                    await state.condition.wait_for(
                        lambda: state.writer is None and not state.readers
                    )
                finally:
                    state.waiting_writers -= 1
                state.writer = task
                state.writer_depth = 1
        try:
            yield
        finally:
            async with state.condition:
                state.writer_depth -= 1
                if state.writer_depth == 0:
                    state.writer = None
                    state.condition.notify_all()
    finally:
        _release(key, state)
