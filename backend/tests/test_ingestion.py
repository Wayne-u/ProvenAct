import hashlib

import pytest

from app.config import get_settings
from app.database import SessionLocal, init_database
from app.ingestion import process_ingestion_job
from app.model_client import ModelClient
from app.models import Document, IngestionJob, KnowledgeBase, ModelProfile
from app.vector_store import VectorStore


@pytest.mark.asyncio
async def test_persistent_ingestion_pipeline(monkeypatch):
    init_database()
    settings = get_settings()
    source = settings.upload_dir / "pipeline.txt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("本地知识库通过持久任务建立索引。", encoding="utf-8")

    async def fake_embeddings(self, texts, *, unload_local=True):
        del unload_local
        return [[1.0, 0.0, 0.0] for _text in texts]

    monkeypatch.setattr(ModelClient, "embeddings", fake_embeddings)
    with SessionLocal() as session:
        profile = ModelProfile(
            name="test embedding",
            kind="embedding",
            provider="openai_compatible",
            base_url="http://invalid/v1",
            model="test",
            dimensions=3,
        )
        session.add(profile)
        session.flush()
        kb = KnowledgeBase(name="pipeline", embedding_profile_id=profile.id)
        session.add(kb)
        session.flush()
        document = Document(
            knowledge_base_id=kb.id,
            name="pipeline.txt",
            source_type="file",
            stored_path=str(source),
            sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            mime_type="text/plain",
        )
        session.add(document)
        session.flush()
        job = IngestionJob(knowledge_base_id=kb.id, document_id=document.id)
        session.add(job)
        session.commit()
        job_id, kb_id, document_id = job.id, kb.id, document.id

    await process_ingestion_job(job_id)

    with SessionLocal() as session:
        completed = session.get(IngestionJob, job_id)
        indexed = session.get(Document, document_id)
        assert completed.status == "succeeded"
        assert completed.progress == 100
        assert indexed.chunk_count == 1
    hits = VectorStore(settings.lance_dir).fts_search(kb_id, "知识库")
    assert hits[0]["document_id"] == document_id
