from __future__ import annotations

import asyncio
import json
import logging

from sqlalchemy import case, func, select, update

from ..features.chat.runs.lifecycle import (
    recover_canceling_runs,
    recover_interrupted_chat_runs,
)
from ..features.chat.runs.dispatcher import process_conversation_run
from ..features.chat.runs.supervisor import ConversationRunSupervisor
from ..features.chat.followups.promotion import promote_followups
from ..features.chat.followups.guidance import recover_orphaned_guidance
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
from ..core.config import get_settings
from ..features.rag.runtime import rag_runtime

logger = logging.getLogger(__name__)


class JobWorker:
    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.stopping = False
        self.run_supervisor = ConversationRunSupervisor(
            process_conversation_run,
            parallelism=get_settings().agent_run_parallelism,
        )

    async def start(self) -> None:
        self.stopping = False
        await self.run_supervisor.start()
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
            recover_canceling_runs(session)
            recover_orphaned_guidance(session)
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
        await self.run_supervisor.stop()
        if self.task:
            await self.task

    def cancel_conversation_run(self, run_id: str) -> bool:
        return self.run_supervisor.cancel(run_id)

    def interrupt_conversation_run_for_guidance(self, run_id: str) -> bool:
        return self.run_supervisor.interrupt_for_guidance(run_id)

    async def run(self) -> None:
        while not self.stopping:
            await promote_followups(
                max(0, get_settings().agent_run_parallelism - self.run_supervisor.active_count)
            )
            await self.run_supervisor.fill()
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
