from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.features.rag.knowledge_cleanup import requeue_knowledge_base_cleanups
from app.features.rag.knowledge_routes import delete_knowledge_base
from app.main import app
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Document, KnowledgeBase, KnowledgeBaseCleanup
from tests.api_client import authenticate


def _document_with_managed_files(knowledge_base_id: str) -> tuple[str, Path, Path]:
    settings = get_settings()
    with SessionLocal() as session:
        document = Document(
            knowledge_base_id=knowledge_base_id,
            name="cleanup.txt",
            source_type="file",
            stored_path="",
            sha256="0" * 64,
        )
        session.add(document)
        session.flush()
        upload_root = settings.upload_dir / knowledge_base_id / document.id
        artifact_root = settings.artifact_dir / knowledge_base_id / document.id
        upload_root.mkdir(parents=True)
        artifact_root.mkdir(parents=True)
        source = upload_root / "source.txt"
        parsed = artifact_root / "parsed.json"
        source.write_text("source", encoding="utf-8")
        parsed.write_text("{}", encoding="utf-8")
        document.stored_path = str(source)
        document.parsed_path = str(parsed)
        session.commit()
        return document.id, source, parsed


def test_committed_delete_defers_failed_vector_cleanup_without_losing_files(
    monkeypatch,
):
    with TestClient(app) as client:
        authenticate(client)
        knowledge_base = client.post(
            "/api/knowledge-bases",
            json={"name": f"cleanup-recovery-{uuid4()}"},
        ).json()
        document_id, source, parsed = _document_with_managed_files(
            knowledge_base["id"]
        )

        def fail_vector_cleanup(_store, _knowledge_base_id):
            raise RuntimeError("injected vector cleanup failure")

        monkeypatch.setattr(
            "app.features.rag.knowledge_cleanup.VectorStore.drop_knowledge_base",
            fail_vector_cleanup,
        )
        response = client.delete(f"/api/knowledge-bases/{knowledge_base['id']}")

        assert response.status_code == 204
        assert all(
            item["id"] != knowledge_base["id"]
            for item in client.get("/api/knowledge-bases").json()
        )
        assert source.is_file()
        assert parsed.is_file()
        with SessionLocal() as session:
            assert session.get(KnowledgeBase, knowledge_base["id"]) is None
            assert session.get(Document, document_id) is None
            cleanup = session.scalar(
                select(KnowledgeBaseCleanup).where(
                    KnowledgeBaseCleanup.knowledge_base_id == knowledge_base["id"]
                )
            )
            assert cleanup is not None
            assert cleanup.status == "queued"
            assert cleanup.attempts == 1

        monkeypatch.setattr(
            "app.features.rag.knowledge_cleanup.VectorStore.drop_knowledge_base",
            lambda _store, _knowledge_base_id: None,
        )
        assert client.delete(
            f"/api/knowledge-bases/{knowledge_base['id']}"
        ).status_code == 204

        assert not source.exists()
        assert not parsed.exists()
        with SessionLocal() as session:
            assert session.scalar(
                select(KnowledgeBaseCleanup.id).where(
                    KnowledgeBaseCleanup.knowledge_base_id == knowledge_base["id"]
                )
            ) is None


def test_database_commit_failure_happens_before_physical_cleanup(monkeypatch):
    init_database()
    with SessionLocal() as session:
        knowledge_base = KnowledgeBase(name=f"cleanup-db-boundary-{uuid4()}")
        session.add(knowledge_base)
        session.commit()
        knowledge_base_id = knowledge_base.id
    _, source, parsed = _document_with_managed_files(knowledge_base_id)

    with SessionLocal() as session:
        def fail_commit() -> None:
            raise RuntimeError("injected commit failure")

        monkeypatch.setattr(
            session,
            "commit",
            fail_commit,
        )
        with pytest.raises(RuntimeError, match="injected commit failure"):
            delete_knowledge_base(knowledge_base_id, session)

    assert source.is_file()
    assert parsed.is_file()
    with SessionLocal() as session:
        assert session.get(KnowledgeBase, knowledge_base_id) is not None
        assert session.scalar(
            select(KnowledgeBaseCleanup.id).where(
                KnowledgeBaseCleanup.knowledge_base_id == knowledge_base_id
            )
        ) is None

    with TestClient(app) as client:
        authenticate(client)
        assert client.delete(f"/api/knowledge-bases/{knowledge_base_id}").status_code == 204


@pytest.mark.parametrize("interrupted_status", ["running", "failed"])
def test_restart_requeues_interrupted_cleanup(interrupted_status):
    init_database()
    with SessionLocal() as session:
        cleanup = KnowledgeBaseCleanup(
            knowledge_base_id=str(uuid4()),
            payload_json='{"document_ids": [], "import_session_ids": []}',
            status=interrupted_status,
            attempts=5,
        )
        session.add(cleanup)
        session.commit()
        cleanup_id = cleanup.id

    with SessionLocal() as session:
        assert requeue_knowledge_base_cleanups(session) >= 1
        session.commit()

    with SessionLocal() as session:
        cleanup = session.get(KnowledgeBaseCleanup, cleanup_id)
        assert cleanup is not None
        assert cleanup.status == "queued"
        session.delete(cleanup)
        session.commit()
