import asyncio
from pathlib import Path

import pytest

from app.runtime.workspace.locks import workspace_lock


@pytest.mark.asyncio
async def test_workspace_lock_is_reentrant_only_for_the_owning_task(tmp_path: Path):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def contender():
        async with workspace_lock(tmp_path):
            entered.set()
            await release.wait()

    async with workspace_lock(tmp_path):
        async with workspace_lock(tmp_path):
            task = asyncio.create_task(contender())
            await asyncio.sleep(0)
            assert not entered.is_set()
    await asyncio.wait_for(entered.wait(), timeout=1)
    release.set()
    await task
