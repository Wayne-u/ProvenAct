from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete

from app.features.files.active_operations import (
    active_knowledge_base_operation,
    begin_zotero_sync,
    end_zotero_sync,
    zotero_sync_canceled,
)
from app.features.files.schemas import ZoteroSyncRequest
from app.features.rag.source_routes import cancel_zotero_sync, import_zotero_library
from app.features.rag.knowledge_routes import delete_knowledge_base
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import (
    DocumentFolder,
    DocumentImportSession,
    EvaluationDataset,
    EvaluationRun,
    IngestionJob,
    KnowledgeBase,
    StorageOperation,
    utcnow,
)


def test_active_knowledge_base_operations_block_deletion():
    init_database()
    with SessionLocal() as session:
        knowledge_base = KnowledgeBase(name=f"active-operations-{uuid4()}")
        session.add(knowledge_base)
        session.flush()
        folder = DocumentFolder(
            knowledge_base_id=knowledge_base.id,
            name="导入目录",
        )
        dataset = EvaluationDataset(
            knowledge_base_id=knowledge_base.id,
            name="活动评测",
        )
        session.add_all([folder, dataset])
        session.flush()

        ingestion = IngestionJob(
            knowledge_base_id=knowledge_base.id,
            status="canceling",
        )
        session.add(ingestion)
        session.flush()
        assert "资料处理" in active_knowledge_base_operation(session, knowledge_base.id)
        ingestion.status = "succeeded"
        session.flush()

        evaluation = EvaluationRun(dataset_id=dataset.id, status="running")
        session.add(evaluation)
        session.flush()
        assert "评测任务" in active_knowledge_base_operation(session, knowledge_base.id)
        with pytest.raises(HTTPException) as exc_info:
            delete_knowledge_base(knowledge_base.id, session)
        assert exc_info.value.status_code == 409
        evaluation.status = "failed"
        session.flush()

        storage = StorageOperation(
            knowledge_base_id=knowledge_base.id,
            operation="purge_folder",
            status="queued",
        )
        session.add(storage)
        session.flush()
        assert "存储处理" in active_knowledge_base_operation(session, knowledge_base.id)
        storage.status = "succeeded"
        session.flush()

        import_session = DocumentImportSession(
            knowledge_base_id=knowledge_base.id,
            folder_id=folder.id,
            root_name="待应用目录",
            status="applying",
            expires_at=utcnow() + timedelta(hours=1),
        )
        session.add(import_session)
        session.flush()
        assert "目录导入" in active_knowledge_base_operation(session, knowledge_base.id)
        import_session.status = "applied"
        session.flush()

        assert begin_zotero_sync(knowledge_base.id)
        assert not begin_zotero_sync(knowledge_base.id)
        assert "Zotero" in active_knowledge_base_operation(session, knowledge_base.id)
        end_zotero_sync(knowledge_base.id)
        assert active_knowledge_base_operation(session, knowledge_base.id) is None

        session.execute(delete(EvaluationRun).where(EvaluationRun.id == evaluation.id))
        session.execute(
            delete(EvaluationDataset).where(EvaluationDataset.id == dataset.id)
        )
        session.execute(
            delete(DocumentImportSession).where(
                DocumentImportSession.id == import_session.id
            )
        )
        session.execute(delete(DocumentFolder).where(DocumentFolder.id == folder.id))
        session.execute(delete(StorageOperation).where(StorageOperation.id == storage.id))
        session.execute(delete(IngestionJob).where(IngestionJob.id == ingestion.id))
        session.delete(knowledge_base)
        session.commit()


@pytest.mark.asyncio
async def test_zotero_sync_registration_is_released_on_preflight_failure(monkeypatch):
    init_database()
    with SessionLocal() as session:
        knowledge_base = KnowledgeBase(name=f"zotero-registration-{uuid4()}")
        session.add(knowledge_base)
        session.commit()

        async def reject_rag(*_args, **_kwargs):
            raise HTTPException(503, "检索不可用")

        monkeypatch.setattr(
            "app.features.rag.source_routes.require_rag",
            reject_rag,
        )
        with pytest.raises(HTTPException) as exc_info:
            await import_zotero_library(
                knowledge_base.id,
                ZoteroSyncRequest(),
                session,
            )
        assert exc_info.value.status_code == 503
        assert active_knowledge_base_operation(session, knowledge_base.id) is None

        session.delete(knowledge_base)
        session.commit()


@pytest.mark.asyncio
async def test_zotero_cancel_only_targets_an_active_sync():
    knowledge_base_id = f"zotero-cancel-{uuid4()}"

    with pytest.raises(HTTPException) as exc_info:
        await cancel_zotero_sync(knowledge_base_id)
    assert exc_info.value.status_code == 409

    assert begin_zotero_sync(knowledge_base_id)
    assert not zotero_sync_canceled(knowledge_base_id)
    response = await cancel_zotero_sync(knowledge_base_id)
    assert response.status_code == 204
    assert zotero_sync_canceled(knowledge_base_id)

    end_zotero_sync(knowledge_base_id)
    assert begin_zotero_sync(knowledge_base_id)
    assert not zotero_sync_canceled(knowledge_base_id)
    end_zotero_sync(knowledge_base_id)
