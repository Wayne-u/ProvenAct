from __future__ import annotations

from threading import Lock

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...persistence.models import (
    DocumentImportSession,
    EvaluationDataset,
    EvaluationRun,
    IngestionJob,
    StorageOperation,
)

_zotero_syncs: set[str] = set()
_zotero_cancel_requests: set[str] = set()
_zotero_syncs_lock = Lock()


def begin_zotero_sync(knowledge_base_id: str) -> bool:
    with _zotero_syncs_lock:
        if knowledge_base_id in _zotero_syncs:
            return False
        _zotero_cancel_requests.discard(knowledge_base_id)
        _zotero_syncs.add(knowledge_base_id)
        return True


def end_zotero_sync(knowledge_base_id: str) -> None:
    with _zotero_syncs_lock:
        _zotero_syncs.discard(knowledge_base_id)
        _zotero_cancel_requests.discard(knowledge_base_id)


def request_zotero_cancel(knowledge_base_id: str) -> bool:
    with _zotero_syncs_lock:
        if knowledge_base_id not in _zotero_syncs:
            return False
        _zotero_cancel_requests.add(knowledge_base_id)
        return True


def zotero_sync_canceled(knowledge_base_id: str) -> bool:
    with _zotero_syncs_lock:
        return knowledge_base_id in _zotero_cancel_requests


def _zotero_sync_active(knowledge_base_id: str) -> bool:
    with _zotero_syncs_lock:
        return knowledge_base_id in _zotero_syncs


def active_knowledge_base_operation(session: Session, knowledge_base_id: str) -> str | None:
    if session.scalar(
        select(IngestionJob.id)
        .where(
            IngestionJob.knowledge_base_id == knowledge_base_id,
            IngestionJob.status.in_({"queued", "running", "canceling"}),
        )
        .limit(1)
    ):
        return "知识库仍有资料处理任务，请先取消并等待任务结束"

    if session.scalar(
        select(EvaluationRun.id)
        .join(EvaluationDataset, EvaluationDataset.id == EvaluationRun.dataset_id)
        .where(
            EvaluationDataset.knowledge_base_id == knowledge_base_id,
            EvaluationRun.status.in_({"queued", "running"}),
        )
        .limit(1)
    ):
        return "知识库仍有评测任务，请等待任务结束"

    if session.scalar(
        select(StorageOperation.id)
        .where(
            StorageOperation.knowledge_base_id == knowledge_base_id,
            StorageOperation.status.in_({"queued", "running"}),
        )
        .limit(1)
    ):
        return "知识库仍有存储处理任务，请等待任务结束"

    if session.scalar(
        select(DocumentImportSession.id)
        .where(
            DocumentImportSession.knowledge_base_id == knowledge_base_id,
            DocumentImportSession.status == "applying",
        )
        .limit(1)
    ):
        return "知识库仍有目录导入任务，请等待任务结束"

    if _zotero_sync_active(knowledge_base_id):
        return "知识库仍有 Zotero 同步任务，请先取消并等待任务结束"
    return None
