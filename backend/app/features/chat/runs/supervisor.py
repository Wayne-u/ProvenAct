from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable

from sqlalchemy import select

from app.features.chat.runs.lifecycle import request_run_cancellation
from app.features.chat.runs.models import ConversationRun
from app.persistence.database import SessionLocal
from app.runtime.tools.model_stream import GUIDANCE_INTERRUPT


logger = logging.getLogger(__name__)
RunProcessor = Callable[[str], Awaitable[None]]


class ConversationRunSupervisor:
    def __init__(self, processor: RunProcessor, *, parallelism: int) -> None:
        if parallelism < 1:
            raise ValueError("会话运行并发数必须大于 0")
        self.processor = processor
        self.parallelism = parallelism
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self._stopping = False

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stopping = False

    @property
    def active_run_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._tasks)

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._tasks)

    def launch(self, run_id: str) -> bool:
        if self._stopping:
            return False
        loop = asyncio.get_running_loop()
        with self._lock:
            if run_id in self._tasks or len(self._tasks) >= self.parallelism:
                return False
            self._loop = loop
            task = loop.create_task(
                self._execute(run_id),
                name=f"conversation-run-{run_id}",
            )
            self._tasks[run_id] = task
        return True

    async def fill(self) -> int:
        if self._stopping:
            return 0
        with self._lock:
            capacity = self.parallelism - len(self._tasks)
            active_ids = tuple(self._tasks)
        if capacity <= 0:
            return 0
        with SessionLocal() as session:
            query = (
                select(ConversationRun.id)
                .where(ConversationRun.status == "queued")
                .order_by(
                    ConversationRun.updated_at,
                    ConversationRun.created_at,
                    ConversationRun.id,
                )
                .limit(capacity)
            )
            if active_ids:
                query = query.where(ConversationRun.id.not_in(active_ids))
            run_ids = list(session.scalars(query))
        return sum(self.launch(run_id) for run_id in run_ids)

    async def _execute(self, run_id: str) -> None:
        task = asyncio.current_task()
        try:
            await self.processor(run_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Conversation supervisor task failed",
                extra={"run_id": run_id},
            )
        finally:
            with self._lock:
                if self._tasks.get(run_id) is task:
                    self._tasks.pop(run_id, None)

    def cancel(self, run_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(run_id)
            loop = self._loop
            if not task or task.done() or not loop:
                return False
        loop.call_soon_threadsafe(task.cancel)
        return True

    def interrupt_for_guidance(self, run_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(run_id)
            loop = self._loop
            if not task or task.done() or not loop:
                return False
        loop.call_soon_threadsafe(task.cancel, GUIDANCE_INTERRUPT)
        return True

    async def wait_for_idle(self) -> None:
        while True:
            with self._lock:
                tasks = tuple(self._tasks.values())
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    async def stop(self) -> None:
        self._stopping = True
        with self._lock:
            active = tuple(self._tasks.items())
        for run_id, task in active:
            request_run_cancellation(run_id)
            task.cancel()
        await self.wait_for_idle()
