import asyncio
from pathlib import Path

import pytest

from app.runtime.workspace import locks
from app.runtime.tools.execution_profile import (
    path_read_profile,
    path_write_profile,
    profiles_compatible,
    workspace_read_profile,
)
from app.runtime.workspace.locks import workspace_access_lock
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


@pytest.mark.asyncio
async def test_different_path_writers_can_overlap(tmp_path: Path):
    both_entered = asyncio.Event()
    release = asyncio.Event()
    active = 0

    async def writer(name: str):
        nonlocal active
        profile = path_write_profile(tmp_path, tmp_path / name)
        async with workspace_access_lock(profile):
            active += 1
            if active == 2:
                both_entered.set()
            await release.wait()
            active -= 1

    tasks = [
        asyncio.create_task(writer("first.txt")),
        asyncio.create_task(writer("second.txt")),
    ]
    await asyncio.wait_for(both_entered.wait(), 1)
    release.set()
    await asyncio.gather(*tasks)
    assert not locks._locks


@pytest.mark.asyncio
async def test_same_path_reader_and_writer_are_serialized(tmp_path: Path):
    reader_entered = asyncio.Event()
    release_writer = asyncio.Event()
    target = tmp_path / "shared.txt"

    async def writer():
        async with workspace_access_lock(path_write_profile(tmp_path, target)):
            await release_writer.wait()

    async def reader():
        async with workspace_access_lock(path_read_profile(tmp_path, target)):
            reader_entered.set()

    writer_task = asyncio.create_task(writer())
    await asyncio.sleep(0)
    reader_task = asyncio.create_task(reader())
    await asyncio.sleep(0)
    assert not reader_entered.is_set()
    release_writer.set()
    await writer_task
    await asyncio.wait_for(reader_entered.wait(), 1)
    await reader_task
    assert not locks._locks


@pytest.mark.asyncio
async def test_workspace_reader_waits_for_any_path_writer(tmp_path: Path):
    scan_entered = asyncio.Event()
    release_writer = asyncio.Event()

    async def writer():
        async with workspace_access_lock(
            path_write_profile(tmp_path, tmp_path / "changed.txt")
        ):
            await release_writer.wait()

    async def scan():
        async with workspace_access_lock(workspace_read_profile(tmp_path)):
            scan_entered.set()

    writer_task = asyncio.create_task(writer())
    await asyncio.sleep(0)
    scan_task = asyncio.create_task(scan())
    await asyncio.sleep(0)
    assert not scan_entered.is_set()
    release_writer.set()
    await writer_task
    await asyncio.wait_for(scan_entered.wait(), 1)
    await scan_task
    assert not locks._locks


def test_execution_profiles_only_batch_non_conflicting_paths(tmp_path: Path):
    first = path_write_profile(tmp_path, tmp_path / "first.txt")
    second = path_write_profile(tmp_path, tmp_path / "second.txt")
    same = path_write_profile(tmp_path, tmp_path / "first.txt")
    scan = workspace_read_profile(tmp_path)

    assert profiles_compatible(first, second) is True
    assert profiles_compatible(first, same) is False
    assert profiles_compatible(first, scan) is False
