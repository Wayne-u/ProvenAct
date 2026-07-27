import asyncio
from pathlib import Path

import pytest

from app.runtime.workspace import locks
from app.runtime.workspace.locks import workspace_lock
from app.runtime.workspace.locks import workspace_read_lock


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
    assert not locks._locks


@pytest.mark.asyncio
async def test_workspace_lock_allows_readers_together_and_blocks_writer(tmp_path: Path):
    readers_entered = 0
    both_reading = asyncio.Event()
    release_readers = asyncio.Event()
    writer_entered = asyncio.Event()

    async def reader():
        nonlocal readers_entered
        async with workspace_read_lock(tmp_path):
            readers_entered += 1
            if readers_entered == 2:
                both_reading.set()
            await release_readers.wait()

    async def writer():
        async with workspace_lock(tmp_path):
            writer_entered.set()

    reader_tasks = [asyncio.create_task(reader()) for _ in range(2)]
    await asyncio.wait_for(both_reading.wait(), 1)
    writer_task = asyncio.create_task(writer())
    await asyncio.sleep(0)
    assert not writer_entered.is_set()

    release_readers.set()
    await asyncio.gather(*reader_tasks)
    await asyncio.wait_for(writer_entered.wait(), 1)
    await writer_task
    assert not locks._locks


@pytest.mark.asyncio
async def test_canceled_workspace_waiter_does_not_leak_registry_entry(tmp_path: Path):
    async with workspace_lock(tmp_path):
        waiter = asyncio.create_task(workspace_read_lock(tmp_path).__aenter__())
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert len(locks._locks) == 1
    assert not locks._locks
