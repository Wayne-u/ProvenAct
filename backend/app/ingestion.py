from __future__ import annotations

import asyncio
import json
import logging
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .chunking import build_chunk_tree
from .config import get_settings
from .database import SessionLocal
from .model_client import ModelClient
from .models import Document, DocumentVersion, IngestionJob, KnowledgeBase, ModelProfile, utcnow
from .parsing import parse_document_isolated
from .vector_store import VectorStore
from .features.files.service import queue_old_versions


settings = get_settings()
logger = logging.getLogger(__name__)


def _update(session: Session, job: IngestionJob, progress: int, status: str | None = None) -> None:
    job.progress = progress
    if status:
        job.status = status
    session.commit()


def _check_canceled(session: Session, job: IngestionJob, document: Document) -> bool:
    """检查任务是否被用户取消；若取消则提交状态并返回 True。"""
    session.refresh(job)
    if job.status == "canceling":
        document.status = "canceled"
        document.error = "用户取消"
        job.status = "canceled"
        job.error = "用户取消"
        job.finished_at = utcnow()
        session.commit()
        return True
    return False


async def process_ingestion_job(
    job_id: str, refresh_fts: bool = True, unload_model: bool = True
) -> None:
    with SessionLocal() as session:
        job = session.get(IngestionJob, job_id)
        if not job or not job.document_id:
            return
        document = session.get(Document, job.document_id)
        kb = session.get(KnowledgeBase, job.knowledge_base_id)
        if not document or not kb:
            raise ValueError("导入任务关联的数据不存在")
        profile = session.get(ModelProfile, kb.embedding_profile_id)
        if not profile or not profile.dimensions:
            raise ValueError("Embedding 配置缺少向量维度")
        job.started_at = utcnow()
        document.status = "running"
        _update(session, job, 5, "running")
        client: ModelClient | None = None
        payload = json.loads(job.payload_json or "{}")
        version = session.get(DocumentVersion, payload.get("version_id")) if payload.get("version_id") else None
        source_path = Path(version.stored_path) if version else Path(document.stored_path)
        try:
            if _check_canceled(session, job, document):
                return
            artifact_path = settings.artifact_dir / kb.id / f"{document.id}.json"
            blocks = await asyncio.to_thread(
                parse_document_isolated, source_path, artifact_path
            )
            parsed_path = str(artifact_path) if artifact_path.exists() else None
            _update(session, job, 30)
            if _check_canceled(session, job, document):
                return
            tree = build_chunk_tree(document.id, document.name, blocks)
            if not tree.children:
                raise ValueError("文档没有可索引内容")
            _update(session, job, 45)
            if _check_canceled(session, job, document):
                return
            client = ModelClient(profile)
            vectors: list[list[float]] = []
            for start in range(0, len(tree.children), 32):
                batch = tree.children[start : start + 32]
                vectors.extend(await client.embeddings([chunk.embedding_text for chunk in batch]))
                job.progress = 45 + int(
                    40 * min(start + len(batch), len(tree.children)) / len(tree.children)
                )
                session.commit()
                if _check_canceled(session, job, document):
                    return
            if unload_model:
                await client.unload()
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
            # 写入向量库后、标记成功前再检查一次，避免取消窗口期被漏掉
            if _check_canceled(session, job, document):
                return
            document.chunk_count = len(tree.children)
            document.index_revision = revision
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
                version.chunk_count = len(tree.children)
                version.index_revision = revision
                document.stored_path = version.stored_path
                document.sha256 = version.sha256
                document.mime_type = version.mime_type
                queue_old_versions(session, document.id)
            document.parsed_path = parsed_path
            job.status = "succeeded"
            job.progress = 100
            job.finished_at = utcnow()
            session.commit()
        except Exception as exc:
            # 取消状态由 _check_canceled 自己处理，这里不再覆盖
            if job.status == "canceled":
                return
            document.status = "failed"
            document.error = str(exc)
            if version:
                version.status = "failed"
                version.error_code = type(exc).__name__
                version.error_message = _safe_error(exc)
                active_version = session.scalar(
                    select(DocumentVersion.id).where(
                        DocumentVersion.document_id == document.id,
                        DocumentVersion.is_active.is_(True),
                    )
                )
                if active_version:
                    document.status = "succeeded"
                    document.error = None
            job.status = "failed"
            job.error = _safe_error(exc)
            job.finished_at = utcnow()
            session.commit()
            raise
        finally:
            if client and unload_model:
                try:
                    await client.unload()
                except Exception:
                    logger.exception("Failed to unload model after ingestion")


def _safe_error(exc: Exception) -> str:
    message = str(exc).splitlines()[-1].strip()
    return message[:500] or type(exc).__name__
