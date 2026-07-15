from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator


_guard = threading.Lock()
_locks: dict[str, asyncio.Lock] = {}


def _key(root: Path) -> str:
    return str(root.resolve(strict=True)).casefold()


@asynccontextmanager
async def workspace_lock(root: Path) -> AsyncIterator[None]:
    key = _key(root)
    with _guard:
        lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        yield
