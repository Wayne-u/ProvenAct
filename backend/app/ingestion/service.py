from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..features.files.managed_storage import (
    resolve_document_source,
    resolve_version_source,
)
from ..features.files.storage_operations import queue_old_versions
from ..features.models.client import ModelClient
from ..persistence.database import SessionLocal
from ..persistence.models import (
    Document,
    DocumentVersion,
    IngestionJob,
    KnowledgeBase,
    ModelProfile,
    utcnow,
)
from ..persistence.vector_store import VectorStore
from .chunking import build_chunk_tree
from .parsing import parse_document_isolated

settings = get_settings()


def _update(session: Session, job: IngestionJob, progress: int, status: str | None = None) -> None:
    job.progress = progress
    if status:
        job.status = status
    session.commit()


def _mark_running(
    document: Document,
    version: DocumentVersion | None,
    keep_active_document: bool,
) -> None:
    if version:
        version.status = "running"
    if not keep_active_document:
        document.status = "running"
        document.error = None


def _check_canceled(
    session: Session,
    job: IngestionJob,
    document: Document,
    version: DocumentVersion | None,
    keep_active_document: bool,
) -> bool:
    session.refresh(job)
    if job.status != "canceling":
        return False
    if version:
        version.status = "canceled"
        version.error_message = "用户取消"
    if not keep_active_document:
        document.status = "canceled"
        document.error = "用户取消"
    job.status = "canceled"
    job.error = "用户取消"
    job.finished_at = utcnow()
    session.commit()
    return True


async def _embed_chunks(
    session: Session,
    job: IngestionJob,
    document: Document,
    version: DocumentVersion | None,
    keep_active_document: bool,
    profile: ModelProfile,
    chunks,
) -> list[list[float]] | None:
    client = ModelClient(profile)
    vectors: list[list[float]] = []
    for start in range(0, len(chunks), 32):
        batch = chunks[start : start + 32]
        vectors.extend(
            await client.embeddings(
                [chunk.embedding_text for chunk in batch], unload_local=False
            )
        )
        job.progress = 45 + int(40 * min(start + len(batch), len(chunks)) / len(chunks))
        session.commit()
        if _check_canceled(session, job, document, version, keep_active_document):
            return None
    return vectors


def _complete_job(
    session: Session,
    job: IngestionJob,
    document: Document,
    version: DocumentVersion | None,
    parsed_path: str | None,
    chunk_count: int,
    revision: str,
) -> None:
    document.chunk_count = chunk_count
    document.index_revision = revision
    document.parsed_path = parsed_path
    document.status = "succeeded"
    document.error = None
    if version:
        for active in session.scalars(
            select(DocumentVersion).where(
                DocumentVersion.document_id == document.id,
                DocumentVersion.is_active.is_(True),
            )
        ):
            active.is_active = False
        version.is_active = True
        version.status = "succeeded"
        version.error_code = None
        version.error_message = None
        version.parsed_path = parsed_path
        version.chunk_count = chunk_count
        version.index_revision = revision
        document.stored_path = version.stored_path
        document.sha256 = version.sha256
        document.mime_type = version.mime_type
        queue_old_versions(session, document.id)
    job.status = "succeeded"
    job.progress = 100
    job.finished_at = utcnow()
    session.commit()


def _fail_job(
    session: Session,
    job: IngestionJob,
    document: Document,
    version: DocumentVersion | None,
    keep_active_document: bool,
    exc: Exception,
) -> None:
    error = _safe_error(exc)
    if version:
        version.status = "failed"
        version.error_code = type(exc).__name__
        version.error_message = error
    if not keep_active_document:
        document.status = "failed"
        document.error = error
    job.status = "failed"
    job.error = error
    job.finished_at = utcnow()
    session.commit()


async def _parse_and_chunk(
    session: Session,
    job: IngestionJob,
    document: Document,
    version: DocumentVersion | None,
    keep_active_document: bool,
    source_path: Path,
    artifact_path: Path,
):
    blocks = await asyncio.to_thread(parse_document_isolated, source_path, artifact_path)
    parsed_path = str(artifact_path) if artifact_path.exists() else None
    _update(session, job, 30)
    if _check_canceled(session, job, document, version, keep_active_document):
        return None
    tree = build_chunk_tree(document.id, document.name, blocks)
    if not tree.children:
        raise ValueError("文档没有可索引内容")
    _update(session, job, 45)
    if _check_canceled(session, job, document, version, keep_active_document):
        return None
    return tree, parsed_path


async def process_ingestion_job(job_id: str, refresh_fts: bool = True) -> None:
    with SessionLocal() as session:
        job = session.get(IngestionJob, job_id)
        if not job or not job.document_id:
            return
        document = session.get(Document, job.document_id)
        kb = session.get(KnowledgeBase, job.knowledge_base_id)
        if not document or not kb:
            raise ValueError("导入任务关联的数据不存在")
        profile = session.get(ModelProfile, kb.embedding_profile_id)
        if not profile or not profile.is_enabled or not profile.dimensions:
            raise ValueError("Embedding 配置已禁用或缺少向量维度")
        payload = json.loads(job.payload_json or "{}")
        version = (
            session.get(DocumentVersion, payload.get("version_id"))
            if payload.get("version_id")
            else None
        )
        active_version = session.scalar(
            select(DocumentVersion).where(
                DocumentVersion.document_id == document.id,
                DocumentVersion.is_active.is_(True),
            )
        )
        keep_active_document = bool(version and active_version and active_version.id != version.id)
        job.started_at = utcnow()
        if _check_canceled(session, job, document, version, keep_active_document):
            return
        _mark_running(document, version, keep_active_document)
        _update(session, job, 5, "running")
        try:
            source_path = (
                resolve_version_source(document, version)
                if version
                else resolve_document_source(document)
            )
            artifact_name = version.id if version else document.id
            artifact_path = settings.artifact_dir / kb.id / document.id / f"{artifact_name}.json"
            prepared = await _parse_and_chunk(
                session,
                job,
                document,
                version,
                keep_active_document,
                source_path,
                artifact_path,
            )
            if prepared is None:
                return
            tree, parsed_path = prepared
            vectors = await _embed_chunks(
                session,
                job,
                document,
                version,
                keep_active_document,
                profile,
                tree.children,
            )
            if vectors is None:
                return
            store = VectorStore(settings.lance_dir)
            revision = str(uuid.uuid4())
            await asyncio.to_thread(
                store.add_document,
                kb.id,
                document.id,
                document.name,
                tree.parents,
                tree.children,
                vectors,
                profile.dimensions,
                revision,
                refresh_fts,
            )
            _complete_job(
                session,
                job,
                document,
                version,
                parsed_path,
                len(tree.children),
                revision,
            )
        except Exception as exc:
            if job.status == "canceled":
                return
            _fail_job(session, job, document, version, keep_active_document, exc)
            raise


def _safe_error(exc: Exception) -> str:
    message = str(exc).splitlines()[-1].strip()
    return message[:500] or type(exc).__name__
