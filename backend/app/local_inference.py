from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


_lock = asyncio.Lock()


@asynccontextmanager
async def local_inference_slot(enabled: bool = True) -> AsyncIterator[None]:
    if not enabled:
        yield
        return
    async with _lock:
        yield
