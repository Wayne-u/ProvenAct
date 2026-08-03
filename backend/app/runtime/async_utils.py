from __future__ import annotations

import asyncio


async def finish_shielded(task: asyncio.Task):
    """Wait for a cleanup-critical task despite repeated cancellation."""
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                return task.result()
