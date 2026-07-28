from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from weakref import WeakKeyDictionary

from app.core.config import get_settings


_GATES: WeakKeyDictionary[
    asyncio.AbstractEventLoop,
    tuple[int, asyncio.Semaphore],
] = WeakKeyDictionary()


@asynccontextmanager
async def local_inference_slot(enabled: bool = True) -> AsyncIterator[None]:
    if not enabled:
        yield
        return
    loop = asyncio.get_running_loop()
    limit = get_settings().local_inference_parallelism
    configured = _GATES.get(loop)
    if configured is None or configured[0] != limit:
        configured = (limit, asyncio.Semaphore(limit))
        _GATES[loop] = configured
    async with configured[1]:
        yield
