from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from sqlalchemy.orm import Session

from .chunking import build_chunk_tree
from .config import get_settings
from .database import SessionLocal
from .model_client import ModelClient
from .models import Document, IngestionJob, KnowledgeBase, ModelProfile, utcnow
from .parsing import parse_document_isolated
from .vector_store import VectorStore


settings = get_settings()


def _update(session: Session, job: IngestionJob, progress: int, status: str | None = None) -> None:
    job.progress = progress
    if status:
        job.status = status
    session.commit()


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
        try:
            artifact_path = settings.artifact_dir / kb.id / f"{document.id}.json"
            blocks = await asyncio.to_thread(
                parse_document_isolated, Path(document.stored_path), artifact_path
            )
            document.parsed_path = str(artifact_path) if artifact_path.exists() else None
            _update(session, job, 30)
            tree = build_chunk_tree(document.id, document.name, blocks)
            if not tree.children:
                raise ValueError("文档没有可索引内容")
            _update(session, job, 45)
            client = ModelClient(profile)
            vectors: list[list[float]] = []
            for start in range(0, len(tree.children), 32):
                batch = tree.children[start : start + 32]
                vectors.extend(await client.embeddings([chunk.embedding_text for chunk in batch]))
                job.progress = 45 + int(
                    40 * min(start + len(batch), len(tree.children)) / len(tree.children)
                )
                session.commit()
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
            document.chunk_count = len(tree.children)
            document.index_revision = revision
            document.status = "succeeded"
            document.error = None
            job.status = "succeeded"
            job.progress = 100
            job.finished_at = utcnow()
            session.commit()
        except Exception as exc:
            document.status = "failed"
            document.error = str(exc)
            job.status = "failed"
            job.error = str(exc)
            job.finished_at = utcnow()
            session.commit()
            raise
