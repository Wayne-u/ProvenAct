import asyncio

import pytest

from app.features.chat.runs.events import (
    notify_run_stream,
    subscribe_run_stream,
    unsubscribe_run_stream,
)


@pytest.mark.asyncio
async def test_run_stream_notification_wakes_each_subscriber():
    first = subscribe_run_stream("run-1")
    second = subscribe_run_stream("run-1")
    try:
        notify_run_stream("run-1")
        await asyncio.wait_for(asyncio.gather(first.wait(), second.wait()), timeout=0.05)
    finally:
        unsubscribe_run_stream("run-1", first)
        unsubscribe_run_stream("run-1", second)
