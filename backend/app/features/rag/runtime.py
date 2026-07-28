from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select

from app.features.models.client import ModelClient
from app.features.rag.local_reranker import reranker
from app.persistence.database import SessionLocal
from app.persistence.models import ModelProfile

logger = logging.getLogger(__name__)
RagState = Literal[
    "disabled",
    "starting",
    "warming_embedding",
    "warming_reranker",
    "ready",
    "unavailable",
    "failed",
    "stopping",
]


class RagUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class RagStatus:
    enabled: bool
    state: RagState
    error: str
    embedding_ready: bool
    reranker_ready: bool


class RagRuntime:
    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        self._restart_task: asyncio.Task[None] | None = None
        self._embedding_profile_id: str | None = None
        self._enabled = False
        self._state: RagState = "disabled"
        self._error = ""
        self._embedding_ready = False
        self._reranker_ready = False

    @property
    def status(self) -> RagStatus:
        return RagStatus(
            enabled=self._enabled,
            state=self._state,
            error=self._error,
            embedding_ready=self._embedding_ready,
            reranker_ready=self._reranker_ready,
        )

    def start_background(self) -> None:
        if self._task and not self._task.done():
            return
        self._enabled = True
        self._state = "starting"
        self._error = ""
        self._embedding_ready = False
        self._reranker_ready = False
        self._task = asyncio.create_task(self._initialize(), name="rag-runtime-start")

    def restart_background(self) -> None:
        if not self._enabled:
            return
        if self._restart_task and not self._restart_task.done():
            return
        self._restart_task = asyncio.create_task(self._restart(), name="rag-runtime-restart")

    async def _restart(self) -> None:
        await self._stop_components()
        if self._enabled:
            self.start_background()

    async def _initialize(self) -> None:
        try:
            with SessionLocal() as session:
                profile = session.scalar(
                    select(ModelProfile).where(
                        ModelProfile.kind == "embedding",
                        ModelProfile.is_enabled.is_(True),
                        ModelProfile.is_default.is_(True),
                    )
                )
                if not profile or not profile.dimensions:
                    self._state = "unavailable"
                    self._error = "尚未配置可用的默认 Embedding"
                    return
                session.expunge(profile)

            self._embedding_profile_id = profile.id
            self._state = "warming_embedding"
            await ModelClient(profile).embeddings(["RAG 预热"], unload_local=False)
            self._embedding_ready = True

            self._state = "warming_reranker"
            await asyncio.to_thread(reranker.warmup)
            self._reranker_ready = True
            self._state = "ready"
            self._error = ""
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error = str(exc)[:500]
            await self._unload_components()
            self._state = "failed"
            self._error = error
            logger.exception("RAG runtime failed to start")

    async def wait_ready(self) -> None:
        task = self._task
        if task and not task.done():
            await asyncio.shield(task)
        if self._state != "ready":
            message = "RAG 已禁用" if self._state == "disabled" else "RAG 当前不可用"
            raise RagUnavailable(self._error or message)

    async def _unload_components(self) -> None:
        if self._embedding_profile_id:
            with SessionLocal() as session:
                profile = session.get(ModelProfile, self._embedding_profile_id)
                if profile:
                    try:
                        await ModelClient(profile).unload()
                    except Exception:
                        logger.exception("Failed to unload embedding model")
        await asyncio.to_thread(reranker.unload)
        self._embedding_profile_id = None
        self._embedding_ready = False
        self._reranker_ready = False

    async def _stop_components(self) -> None:
        self._state = "stopping"
        task = self._task
        self._task = None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self._unload_components()
        self._state = "disabled" if not self._enabled else "unavailable"

    async def disable(self) -> None:
        self._enabled = False
        await self.stop()
        self._error = ""
        self._state = "disabled"

    async def stop(self) -> None:
        restart_task = self._restart_task
        self._restart_task = None
        if (
            restart_task
            and restart_task is not asyncio.current_task()
            and not restart_task.done()
        ):
            restart_task.cancel()
            try:
                await restart_task
            except asyncio.CancelledError:
                pass
        await self._stop_components()


rag_runtime = RagRuntime()
