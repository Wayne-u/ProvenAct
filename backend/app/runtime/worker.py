from __future__ import annotations

import asyncio
import json
import logging
import threading

from sqlalchemy import case, delete, func, select, update

from ..features.chat.models import ConversationRun, ResearchStep, RunEvent, ToolExecution
from ..features.chat.recovery import (
    recover_canceling_runs,
    recover_interrupted_chat_runs,
)
from ..features.chat.run_lifecycle import request_run_cancellation
from ..features.chat.run_dispatcher import process_conversation_run
from ..features.files.service import cancel_document_ingestion
from ..features.files.storage_operations import (
    cleanup_expired_import_sessions,
    finalize_import_sessions,
    process_storage_operation,
    queue_expired_trash,
)
from ..features.rag.evaluation import process_evaluation_run
from ..features.rag.knowledge_cleanup import (
    process_knowledge_base_cleanup,
    requeue_knowledge_base_cleanups,
)
from ..ingestion.service import process_ingestion_job
from ..persistence.database import SessionLocal
from ..persistence.models import (
    Document,
    IngestionJob,
    KnowledgeBaseCleanup,
    StorageOperation,
)
from .rag_runtime import rag_runtime

logger = logging.getLogger(__name__)


class JobWorker:
    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.stopping = False
        self.active_run_id: str | None = None
        self.active_run_task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._active_run_lock = threading.Lock()

    async def start(self) -> None:
        self.stopping = False
        self._loop = asyncio.get_running_loop()
        with SessionLocal() as session:
            session.execute(
                update(IngestionJob)
                .where(IngestionJob.status == "running")
                .values(status="queued", progress=0, error=None)
            )
            session.execute(
                update(IngestionJob)
                .where(IngestionJob.status == "canceling")
                .values(status="canceled", error="服务重启，取消状态丢失", finished_at=func.now())
            )
            recover_interrupted_chat_runs(session)
            interrupted_research_runs = list(
                session.scalars(
                    select(ConversationRun).where(
                        ConversationRun.mode == "deep_research",
                        ConversationRun.status == "running",
                    )
                )
            )
            for run in interrupted_research_runs:
                running_execution_ids = list(
                    session.scalars(
                        select(ToolExecution.id).where(
                            ToolExecution.run_id == run.id,
                            ToolExecution.status == "running",
                        )
                    )
                )
                if running_execution_ids:
                    session.execute(
                        delete(RunEvent).where(
                            RunEvent.tool_execution_id.in_(running_execution_ids)
                        )
                    )
                    session.execute(
                        delete(ToolExecution).where(ToolExecution.id.in_(running_execution_ids))
                    )
                session.execute(
                    update(ResearchStep)
                    .where(ResearchStep.run_id == run.id, ResearchStep.status == "running")
                    .values(status="pending", current_activity="服务重启后重新调度")
                )
                session.execute(
                    update(ResearchStep)
                    .where(
                        ResearchStep.run_id == run.id,
                        ResearchStep.status == "reviewing_active",
                    )
                    .values(status="reviewing", current_activity="已提交评审")
                )
                run.status = "queued"
                run.current_activity = "服务重启后恢复研究"
            recover_canceling_runs(session)
            session.execute(
                update(StorageOperation)
                .where(StorageOperation.status == "running")
                .values(status="queued")
            )
            requeue_knowledge_base_cleanups(session)
            deleted_documents = list(
                session.scalars(
                    select(Document).where(
                        Document.deleted_at.is_not(None),
                        Document.id.in_(
                            select(IngestionJob.document_id).where(
                                IngestionJob.status.in_({"queued", "running", "canceling"})
                            )
                        ),
                    )
                )
            )
            cancel_document_ingestion(session, deleted_documents, "资料已在回收站")
            for document in deleted_documents:
                if document.status in {"queued", "running"}:
                    document.status = "canceled"
                    document.error = "资料已在回收站"
            session.commit()
        self.task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        self.stopping = True
        with self._active_run_lock:
            active = self.active_run_task
            active_run_id = self.active_run_id
        if active and not active.done():
            if active_run_id:
                request_run_cancellation(active_run_id)
            active.cancel()
        if self.task:
            await self.task

    def cancel_conversation_run(self, run_id: str) -> bool:
        with self._active_run_lock:
            task = self.active_run_task
            loop = self._loop
            if self.active_run_id != run_id or not task or task.done() or not loop:
                return False
        loop.call_soon_threadsafe(task.cancel)
        return True

    async def _run_conversation(self, run_id: str) -> None:
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        task = asyncio.create_task(
            process_conversation_run(run_id),
            name=f"conversation-run-{run_id}",
        )
        with self._active_run_lock:
            self.active_run_id = run_id
            self.active_run_task = task
        try:
            await task
        finally:
            with self._active_run_lock:
                if self.active_run_task is task:
                    self.active_run_id = None
                    self.active_run_task = None

    async def run(self) -> None:
        while not self.stopping:
            with SessionLocal() as session:
                run_id = session.scalar(
                    select(ConversationRun.id)
                    .where(ConversationRun.status == "queued")
                    .order_by(ConversationRun.updated_at)
                    .limit(1)
                )
            if run_id:
                await self._run_conversation(run_id)
                continue
            with SessionLocal() as session:
                cleanup = session.scalar(
                    select(KnowledgeBaseCleanup)
                    .where(KnowledgeBaseCleanup.status == "queued")
                    .order_by(KnowledgeBaseCleanup.created_at)
                    .limit(1)
                )
                if cleanup:
                    try:
                        process_knowledge_base_cleanup(session, cleanup)
                    except Exception:
                        logger.exception(
                            "Knowledge base cleanup failed",
                            extra={"cleanup_id": cleanup.id},
                        )
                    continue
            with SessionLocal() as session:
                operation = session.scalar(
                    select(StorageOperation)
                    .where(StorageOperation.status == "queued")
                    .order_by(
                        case((StorageOperation.operation == "purge_folder", 1), else_=0),
                        StorageOperation.created_at,
                    )
                    .limit(1)
                )
                if operation:
                    try:
                        process_storage_operation(session, operation)
                    except Exception:
                        logger.exception(
                            "Storage cleanup operation failed",
                            extra={"operation_id": operation.id},
                        )
                    continue
            with SessionLocal() as session:
                job = session.scalar(
                    select(IngestionJob)
                    .where(IngestionJob.status == "queued")
                    .order_by(IngestionJob.created_at)
                    .limit(1)
                )
                job_id = job.id if job else None
                job_type = job.job_type if job else None
                payload = json.loads(job.payload_json) if job else {}
            if not job_id:
                with SessionLocal() as session:
                    changed = (
                        queue_expired_trash(session)
                        + cleanup_expired_import_sessions(session)
                        + finalize_import_sessions(session)
                    )
                    if changed:
                        session.commit()
                await asyncio.sleep(0.5)
                continue
            rag_state = rag_runtime.status.state
            if rag_state == "disabled":
                await asyncio.sleep(0.5)
                continue
            if rag_state in {"starting", "warming_embedding", "warming_reranker"}:
                await asyncio.sleep(0.5)
                continue
            if rag_state != "ready":
                with SessionLocal() as session:
                    job = session.get(IngestionJob, job_id)
                    if job:
                        job.status = "failed"
                        job.error = rag_runtime.status.error or "RAG 当前不可用"
                        session.commit()
                continue
            try:
                if job_type == "evaluate":
                    await process_evaluation_run(payload["run_id"])
                    with SessionLocal() as session:
                        job = session.get(IngestionJob, job_id)
                        if job:
                            job.status = "succeeded"
                            job.progress = 100
                            session.commit()
                else:
                    await process_ingestion_job(job_id)
            except Exception:
                logger.exception("Background job failed", extra={"job_id": job_id})
                with SessionLocal() as session:
                    job = session.get(IngestionJob, job_id)
                    if job and job.status not in {"failed", "canceled"}:
                        job.status = "failed"
                        session.commit()


worker = JobWorker()
