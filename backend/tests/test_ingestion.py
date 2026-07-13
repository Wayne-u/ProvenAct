import hashlib
import json

import pytest

from app.config import get_settings
from app.database import SessionLocal, init_database
from app.ingestion import process_ingestion_job
from app.model_client import ModelClient
from app.models import Document, DocumentVersion, IngestionJob, KnowledgeBase, ModelProfile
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


@pytest.mark.asyncio
async def test_failed_update_keeps_active_version_available(monkeypatch):
    init_database()
    settings = get_settings()
    old_source = settings.upload_dir / "active.txt"
    new_source = settings.upload_dir / "pending.txt"
    old_source.write_text("已生效内容", encoding="utf-8")
    new_source.write_text("待更新内容", encoding="utf-8")

    def fail_parse(*_args):
        raise ValueError("解析失败")

    monkeypatch.setattr("app.ingestion.parse_document_isolated", fail_parse)
    with SessionLocal() as session:
        profile = ModelProfile(
            name="update embedding",
            kind="embedding",
            provider="openai_compatible",
            base_url="http://invalid/v1",
            model="test",
            dimensions=3,
        )
        session.add(profile)
        session.flush()
        kb = KnowledgeBase(name="update", embedding_profile_id=profile.id)
        session.add(kb)
        session.flush()
        document = Document(
            knowledge_base_id=kb.id,
            name="active.txt",
            source_type="file",
            stored_path=str(old_source),
            sha256=hashlib.sha256(old_source.read_bytes()).hexdigest(),
            mime_type="text/plain",
            status="succeeded",
            chunk_count=2,
            index_revision="active-revision",
        )
        session.add(document)
        session.flush()
        active = DocumentVersion(
            document_id=document.id,
            version_number=1,
            is_active=True,
            sha256=document.sha256,
            size_bytes=old_source.stat().st_size,
            mime_type="text/plain",
            stored_path=str(old_source),
            status="succeeded",
            chunk_count=2,
            index_revision="active-revision",
        )
        pending = DocumentVersion(
            document_id=document.id,
            version_number=2,
            sha256=hashlib.sha256(new_source.read_bytes()).hexdigest(),
            size_bytes=new_source.stat().st_size,
            mime_type="text/plain",
            stored_path=str(new_source),
        )
        session.add_all([active, pending])
        session.flush()
        job = IngestionJob(
            knowledge_base_id=kb.id,
            document_id=document.id,
            payload_json=json.dumps({"version_id": pending.id}),
        )
        session.add(job)
        session.commit()
        job_id, document_id, active_id, pending_id = (
            job.id,
            document.id,
            active.id,
            pending.id,
        )

    with pytest.raises(ValueError, match="解析失败"):
        await process_ingestion_job(job_id)

    with SessionLocal() as session:
        document = session.get(Document, document_id)
        active = session.get(DocumentVersion, active_id)
        pending = session.get(DocumentVersion, pending_id)
        job = session.get(IngestionJob, job_id)
        assert document.status == "succeeded"
        assert document.stored_path == str(old_source)
        assert document.index_revision == "active-revision"
        assert active.is_active is True
        assert pending.is_active is False
        assert pending.status == "failed"
        assert job.status == "failed"
