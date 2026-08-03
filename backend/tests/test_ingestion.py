import hashlib
import json
from datetime import timedelta

import pytest
from sqlalchemy import delete

from app.core.config import get_settings
from app.features.files.service import trash_documents
from app.features.files.storage_operations import delete_document_records
from app.features.models.client import ModelClient
from app.ingestion.service import process_ingestion_job
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import (
    Document,
    DocumentFolder,
    DocumentImportEntry,
    DocumentImportSession,
    DocumentVersion,
    IngestionJob,
    KnowledgeBase,
    ModelProfile,
    StorageOperation,
    utcnow,
)
from app.persistence.vector_store import VectorStore
from app.background.worker import JobWorker


def test_trashing_queued_document_cancels_ingestion() -> None:
    init_database()
    with SessionLocal() as session:
        session.execute(delete(StorageOperation))
        profile = ModelProfile(
            name="trash embedding",
            kind="embedding",
            provider="openai_compatible",
            base_url="http://invalid/v1",
            model="test",
            dimensions=3,
        )
        session.add(profile)
        session.flush()
        kb = KnowledgeBase(name="trash queued", embedding_profile_id=profile.id)
        session.add(kb)
        session.flush()
        folder = DocumentFolder(knowledge_base_id=kb.id, name="queued folder")
        session.add(folder)
        session.flush()
        document = Document(
            knowledge_base_id=kb.id,
            primary_folder_id=folder.id,
            name="queued.h",
            source_type="file",
            stored_path="queued.h",
            sha256="queued",
            mime_type="text/plain",
        )
        session.add(document)
        session.flush()
        job = IngestionJob(knowledge_base_id=kb.id, document_id=document.id)
        session.add(job)
        session.flush()
        import_session = DocumentImportSession(
            knowledge_base_id=kb.id,
            folder_id=folder.id,
            root_name="queued folder",
            expires_at=utcnow() + timedelta(hours=1),
        )
        session.add(import_session)
        session.flush()
        entry = DocumentImportEntry(
            session_id=import_session.id,
            document_id=document.id,
            relative_path="queued.h",
            change_type="new",
        )
        session.add(entry)
        session.flush()

        trash_documents(session, [document])
        session.commit()

        assert document.deleted_at is not None
        assert document.status == "canceled"
        assert job.status == "canceled"
        assert job.finished_at is not None

        delete_document_records(session, document)
        session.commit()
        assert entry.document_id is None
        assert session.get(Document, document.id) is None


@pytest.mark.asyncio
async def test_storage_cleanup_precedes_queued_ingestion(monkeypatch) -> None:
    init_database()
    with SessionLocal() as session:
        session.execute(delete(StorageOperation))
        profile = ModelProfile(
            name="cleanup embedding",
            kind="embedding",
            provider="openai_compatible",
            base_url="http://invalid/v1",
            model="test",
            dimensions=3,
        )
        session.add(profile)
        session.flush()
        kb = KnowledgeBase(name="cleanup priority", embedding_profile_id=profile.id)
        session.add(kb)
        session.flush()
        session.add(IngestionJob(knowledge_base_id=kb.id))
        operation = StorageOperation(
            knowledge_base_id=kb.id,
            operation="purge_folder",
            payload_json='{"folder_ids": []}',
        )
        session.add(operation)
        session.commit()
        operation_id = operation.id

    runner = JobWorker()
    processed: list[str] = []

    def process_once(_session, queued_operation) -> None:
        processed.append(queued_operation.id)
        runner.stopping = True

    monkeypatch.setattr("app.background.worker.process_storage_operation", process_once)
    await runner.run()
    assert processed[0] == operation_id


@pytest.mark.asyncio
async def test_persistent_ingestion_pipeline(monkeypatch):
    init_database()
    settings = get_settings()

    unload_flags: list[bool] = []

    async def fake_embeddings(self, texts, *, unload_local=True):
        unload_flags.append(unload_local)
        return [[1.0, 0.0, 0.0] for _text in texts]

    unloads = 0

    async def fake_unload(self):
        nonlocal unloads
        unloads += 1

    monkeypatch.setattr(ModelClient, "embeddings", fake_embeddings)
    monkeypatch.setattr(ModelClient, "unload", fake_unload)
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
            stored_path="",
            sha256="",
            mime_type="text/plain",
        )
        session.add(document)
        session.flush()
        source = settings.upload_dir / kb.id / document.id / "pipeline.txt"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("本地知识库通过持久任务建立索引。", encoding="utf-8")
        document.stored_path = str(source)
        document.sha256 = hashlib.sha256(source.read_bytes()).hexdigest()
        job = IngestionJob(knowledge_base_id=kb.id, document_id=document.id)
        session.add(job)
        session.commit()
        job_id, kb_id, document_id = job.id, kb.id, document.id

    await process_ingestion_job(job_id)
    assert unload_flags and not any(unload_flags)
    assert unloads == 0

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

    def fail_parse(*_args):
        raise ValueError("解析失败")

    monkeypatch.setattr("app.ingestion.service.parse_document_isolated", fail_parse)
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
            stored_path="",
            sha256="",
            mime_type="text/plain",
            status="succeeded",
            chunk_count=2,
            index_revision="active-revision",
        )
        session.add(document)
        session.flush()
        old_source = settings.upload_dir / kb.id / document.id / "v1" / "active.txt"
        new_source = settings.upload_dir / kb.id / document.id / "v2" / "pending.txt"
        old_source.parent.mkdir(parents=True, exist_ok=True)
        new_source.parent.mkdir(parents=True, exist_ok=True)
        old_source.write_text("已生效内容", encoding="utf-8")
        new_source.write_text("待更新内容", encoding="utf-8")
        document.stored_path = str(old_source)
        document.sha256 = hashlib.sha256(old_source.read_bytes()).hexdigest()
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
