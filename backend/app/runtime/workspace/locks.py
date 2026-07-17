from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator


_guard = threading.Lock()


@dataclass
class _LockState:
    lock: asyncio.Lock
    owner: asyncio.Task[object] | None = None
    depth: int = 0


_locks: dict[str, _LockState] = {}


def _key(root: Path) -> str:
    return str(root.resolve(strict=True)).casefold()


@asynccontextmanager
async def workspace_lock(root: Path) -> AsyncIterator[None]:
    key = _key(root)
    task = asyncio.current_task()
    if task is None:
        raise RuntimeError("工作区锁必须在 asyncio task 中使用")
    with _guard:
        state = _locks.setdefault(key, _LockState(asyncio.Lock()))
        reentrant = state.owner is task
        if reentrant:
            state.depth += 1
    if reentrant:
        try:
            yield
        finally:
            with _guard:
                state.depth -= 1
        return
    await state.lock.acquire()
    with _guard:
        state.owner = task
        state.depth = 1
    try:
        yield
    finally:
        with _guard:
            state.depth = 0
            state.owner = None
        state.lock.release()
