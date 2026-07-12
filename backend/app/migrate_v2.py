from __future__ import annotations

import asyncio
import sys

from sqlalchemy import delete, select

from .config import get_settings
from .database import SessionLocal, init_database
from .ingestion import process_ingestion_job
from .model_client import ModelClient
from .models import Document, IngestionJob, KnowledgeBase, ModelProfile
from .vector_store import VectorStore


ZOTERO_INITIAL_LIMIT = 30


async def _unload_embedding_models(knowledge_base_ids: set[str]) -> None:
    with SessionLocal() as session:
        profile_ids = {
            session.get(KnowledgeBase, knowledge_base_id).embedding_profile_id
            for knowledge_base_id in knowledge_base_ids
        }
        profiles = [session.get(ModelProfile, profile_id) for profile_id in profile_ids]
    for profile in profiles:
        await ModelClient(profile).unload()


async def migrate() -> None:
    init_database()
    store = VectorStore(get_settings().lance_dir)
    for table in list(store.db.list_tables().tables):
        if table.startswith("kb_"):
            store.db.drop_table(table)

    with SessionLocal() as session:
        session.execute(delete(IngestionJob).where(IngestionJob.job_type == "ingest"))
        ordinary = list(session.scalars(select(Document).where(Document.source_type != "zotero")))
        zotero = list(
            session.scalars(
                select(Document)
                .where(Document.source_type == "zotero")
                .order_by(Document.updated_at.desc())
            )
        )
        selected = ordinary + zotero[:ZOTERO_INITIAL_LIMIT]
        selected_ids = {item.id for item in selected}
        for document in ordinary + zotero:
            document.index_revision = None
            document.chunk_count = 0
            document.error = None
            document.status = "queued" if document.id in selected_ids else "deferred"
        jobs = [
            IngestionJob(knowledge_base_id=document.knowledge_base_id, document_id=document.id)
            for document in selected
        ]
        session.add_all(jobs)
        session.commit()
        job_ids = [item.id for item in jobs]

    failures: list[str] = []
    for index, job_id in enumerate(job_ids, 1):
        print(f"[{index}/{len(job_ids)}] rebuilding {job_id}", flush=True)
        try:
            await process_ingestion_job(job_id, refresh_fts=False, unload_model=False)
        except Exception as exc:
            failures.append(f"{job_id}: {exc}")
    knowledge_base_ids = {item.knowledge_base_id for item in selected}
    for knowledge_base_id in knowledge_base_ids:
        store.refresh_fts_index(knowledge_base_id)
    await _unload_embedding_models(knowledge_base_ids)
    if failures:
        raise RuntimeError("RAG v2 重建失败：\n" + "\n".join(failures))
    print(
        f"RAG v2 rebuild complete: {len(ordinary)} non-Zotero + "
        f"{min(len(zotero), ZOTERO_INITIAL_LIMIT)} Zotero; {max(0, len(zotero) - ZOTERO_INITIAL_LIMIT)} deferred",
        flush=True,
    )


async def retry_failed() -> None:
    init_database()
    with SessionLocal() as session:
        documents = list(session.scalars(select(Document).where(Document.status == "failed")))
        jobs: list[IngestionJob] = []
        for document in documents:
            job = session.scalar(
                select(IngestionJob)
                .where(IngestionJob.document_id == document.id)
                .order_by(IngestionJob.created_at.desc())
            )
            if job is None:
                job = IngestionJob(
                    knowledge_base_id=document.knowledge_base_id,
                    document_id=document.id,
                )
                session.add(job)
            job.status = "queued"
            job.progress = 0
            job.error = None
            document.status = "queued"
            document.error = None
            jobs.append(job)
        session.commit()
        job_ids = [job.id for job in jobs]

    failures: list[str] = []
    for index, job_id in enumerate(job_ids, 1):
        print(f"[{index}/{len(job_ids)}] retrying {job_id}", flush=True)
        try:
            await process_ingestion_job(job_id, refresh_fts=False, unload_model=False)
        except Exception as exc:
            failures.append(f"{job_id}: {exc}")
    with SessionLocal() as session:
        knowledge_base_ids = {
            session.get(IngestionJob, job_id).knowledge_base_id for job_id in job_ids
        }
    store = VectorStore(get_settings().lance_dir)
    for knowledge_base_id in knowledge_base_ids:
        store.refresh_fts_index(knowledge_base_id)
    await _unload_embedding_models(knowledge_base_ids)
    if failures:
        raise RuntimeError("RAG v2 retry failed:\n" + "\n".join(failures))
    print(f"RAG v2 retry complete: {len(job_ids)} documents", flush=True)


if __name__ == "__main__":
    asyncio.run(retry_failed() if "--retry-failed" in sys.argv else migrate())
