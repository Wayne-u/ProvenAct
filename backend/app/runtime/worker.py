from __future__ import annotations

import asyncio
import json
import logging

from sqlalchemy import case, delete, func, select, update

from ..features.chat.models import ConversationRun, ResearchStep, RunEvent, ToolExecution
from ..features.chat.run_dispatcher import process_conversation_run
from ..features.files.service import cancel_document_ingestion
from ..features.files.storage_operations import (
    cleanup_expired_import_sessions,
    finalize_import_sessions,
    process_storage_operation,
    queue_expired_trash,
)
from ..features.rag.evaluation import process_evaluation_run
from ..ingestion.service import process_ingestion_job
from ..persistence.database import SessionLocal
from ..persistence.models import Document, IngestionJob, Message, StorageOperation
from .rag_runtime import rag_runtime

logger = logging.getLogger(__name__)


class JobWorker:
    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.stopping = False

    async def start(self) -> None:
        self.stopping = False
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
            interrupted_chat_runs = list(
                session.scalars(
                    select(ConversationRun).where(
                        ConversationRun.mode == "chat",
                        ConversationRun.status == "running",
                    )
                )
            )
            for run in interrupted_chat_runs:
                has_checkpoint = bool(json.loads(run.tool_checkpoint_json or "{}"))
                if has_checkpoint:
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
                            delete(ToolExecution).where(
                                ToolExecution.id.in_(running_execution_ids)
                            )
                        )
                else:
                    session.execute(delete(RunEvent).where(RunEvent.run_id == run.id))
                    session.execute(delete(ToolExecution).where(ToolExecution.run_id == run.id))
                    run.tool_calls_used = 0
                run.status = "queued"
                run.stage = "queued"
                run.current_activity = (
                    "服务重启后从审批检查点恢复"
                    if has_checkpoint
                    else "服务重启后重新执行"
                )
                if not has_checkpoint:
                    run.started_at = None
                assistant = session.get(Message, run.assistant_message_id)
                if assistant:
                    assistant.status = "queued"
                    assistant.content = ""
                    assistant.citations_json = "[]"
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
            session.execute(
                update(ConversationRun)
                .where(ConversationRun.status == "canceling")
                .values(status="canceled", stage="canceled", finished_at=func.now())
            )
            session.execute(
                update(StorageOperation)
                .where(StorageOperation.status == "running")
                .values(status="queued")
            )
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
        if self.task:
            await self.task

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
                await process_conversation_run(run_id)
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
