import json
from datetime import timedelta
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.features.files.managed_storage import (
    ManagedStorageError,
    resolve_document_source,
    resolve_version_source,
)
from app.features.files.storage_operations import (
    cleanup_expired_import_sessions,
    delete_document_records,
    process_storage_operation,
)
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import (
    Document,
    DocumentFolder,
    DocumentImportEntry,
    DocumentImportSession,
    DocumentVersion,
    KnowledgeBase,
    StorageOperation,
    utcnow,
)


def test_document_purge_preserves_external_paths_and_removes_managed_roots(
    tmp_path: Path,
) -> None:
    init_database()
    external_source = tmp_path / "project.py"
    external_parsed = tmp_path / "project.json"
    external_source.write_text("print('keep')", encoding="utf-8")
    external_parsed.write_text('{"keep": true}', encoding="utf-8")

    with SessionLocal() as session:
        knowledge_base = KnowledgeBase(name="managed document purge")
        session.add(knowledge_base)
        session.flush()
        document = Document(
            knowledge_base_id=knowledge_base.id,
            name="unsafe.txt",
            source_type="file",
            stored_path=str(external_source),
            parsed_path=str(external_parsed),
            sha256="0" * 64,
        )
        session.add(document)
        session.flush()
        version = DocumentVersion(
            document_id=document.id,
            version_number=1,
            stored_path=str(external_source),
            parsed_path=str(external_parsed),
            sha256=document.sha256,
        )
        session.add(version)
        session.flush()

        settings = get_settings()
        upload_root = settings.upload_dir / knowledge_base.id / document.id
        artifact_root = settings.artifact_dir / knowledge_base.id / document.id
        (upload_root / "v1").mkdir(parents=True)
        artifact_root.mkdir(parents=True)
        (upload_root / "v1" / "managed.txt").write_text("remove", encoding="utf-8")
        (artifact_root / f"{version.id}.json").write_text("{}", encoding="utf-8")

        delete_document_records(session, document)
        session.commit()

    assert external_source.read_text(encoding="utf-8") == "print('keep')"
    assert external_parsed.read_text(encoding="utf-8") == '{"keep": true}'
    assert not upload_root.exists()
    assert not artifact_root.exists()


def test_version_purge_preserves_external_paths_and_removes_managed_version(
    tmp_path: Path,
) -> None:
    init_database()
    external_source = tmp_path / "project-version.py"
    external_parsed = tmp_path / "project-version.json"
    external_source.write_text("print('keep version')", encoding="utf-8")
    external_parsed.write_text('{"keep": "version"}', encoding="utf-8")

    with SessionLocal() as session:
        knowledge_base = KnowledgeBase(name="managed version purge")
        session.add(knowledge_base)
        session.flush()
        document = Document(
            knowledge_base_id=knowledge_base.id,
            name="versioned.txt",
            source_type="file",
            stored_path="pending",
            sha256="1" * 64,
        )
        session.add(document)
        session.flush()
        version = DocumentVersion(
            document_id=document.id,
            version_number=2,
            stored_path=str(external_source),
            parsed_path=str(external_parsed),
            sha256="2" * 64,
        )
        session.add(version)
        session.flush()

        settings = get_settings()
        upload_root = settings.upload_dir / knowledge_base.id / document.id
        version_root = upload_root / "v2"
        artifact_root = settings.artifact_dir / knowledge_base.id / document.id
        version_root.mkdir(parents=True)
        artifact_root.mkdir(parents=True)
        active_file = upload_root / "active.txt"
        active_file.write_text("active", encoding="utf-8")
        (version_root / "managed.txt").write_text("remove", encoding="utf-8")
        version_artifact = artifact_root / f"{version.id}.json"
        version_artifact.write_text("{}", encoding="utf-8")
        current_artifact = artifact_root / f"{document.id}.json"
        current_artifact.write_text('{"active": true}', encoding="utf-8")
        operation = StorageOperation(
            knowledge_base_id=knowledge_base.id,
            document_id=document.id,
            operation="purge_version",
            payload_json=json.dumps({"version_id": version.id}),
        )
        session.add(operation)
        session.commit()
        version_id = version.id

        process_storage_operation(session, operation)

        assert session.get(DocumentVersion, version_id) is None
        assert operation.status == "succeeded"

    assert external_source.read_text(encoding="utf-8") == "print('keep version')"
    assert external_parsed.read_text(encoding="utf-8") == '{"keep": "version"}'
    assert active_file.read_text(encoding="utf-8") == "active"
    assert current_artifact.read_text(encoding="utf-8") == '{"active": true}'
    assert not version_root.exists()
    assert not version_artifact.exists()


def test_expired_import_cleanup_ignores_corrupted_staged_path(tmp_path: Path) -> None:
    init_database()
    external_file = tmp_path / "project-import.txt"
    external_file.write_text("keep import", encoding="utf-8")

    with SessionLocal() as session:
        knowledge_base = KnowledgeBase(name="managed import cleanup")
        session.add(knowledge_base)
        session.flush()
        folder = DocumentFolder(knowledge_base_id=knowledge_base.id, name="import")
        session.add(folder)
        session.flush()
        import_session = DocumentImportSession(
            knowledge_base_id=knowledge_base.id,
            folder_id=folder.id,
            root_name="import",
            expires_at=utcnow() - timedelta(minutes=1),
        )
        session.add(import_session)
        session.flush()
        session.add(
            DocumentImportEntry(
                session_id=import_session.id,
                relative_path="import/file.txt",
                change_type="new",
                staged_path=str(external_file),
            )
        )
        staging_root = get_settings().upload_dir / ".staging" / import_session.id
        staging_root.mkdir(parents=True)
        (staging_root / "managed.txt").write_text("remove", encoding="utf-8")
        session.commit()

        assert cleanup_expired_import_sessions(session) == 1
        session.commit()
        assert import_session.status == "expired"

    assert external_file.read_text(encoding="utf-8") == "keep import"
    assert not staging_root.exists()


def test_source_resolution_rejects_external_and_cross_version_paths(tmp_path: Path) -> None:
    init_database()
    external_file = tmp_path / "project-secret.txt"
    external_file.write_text("secret", encoding="utf-8")

    with SessionLocal() as session:
        knowledge_base = KnowledgeBase(name="managed source resolution")
        session.add(knowledge_base)
        session.flush()
        document = Document(
            knowledge_base_id=knowledge_base.id,
            name="managed.txt",
            source_type="file",
            stored_path=str(external_file),
            sha256="3" * 64,
        )
        session.add(document)
        session.flush()
        active_file = (
            get_settings().upload_dir
            / knowledge_base.id
            / document.id
            / "v1"
            / "active.txt"
        )
        active_file.parent.mkdir(parents=True)
        active_file.write_text("active", encoding="utf-8")
        version = DocumentVersion(
            document_id=document.id,
            version_number=2,
            stored_path=str(active_file),
            sha256="4" * 64,
        )
        session.add(version)
        session.flush()

        with pytest.raises(ManagedStorageError, match="超出资料目录"):
            resolve_document_source(document)
        with pytest.raises(ManagedStorageError, match="超出资料目录"):
            resolve_version_source(document, version)


def test_source_resolution_rejects_redirected_document_root(tmp_path: Path) -> None:
    init_database()
    with SessionLocal() as session:
        knowledge_base = KnowledgeBase(name="redirected managed source")
        session.add(knowledge_base)
        session.flush()
        document = Document(
            knowledge_base_id=knowledge_base.id,
            name="redirected.txt",
            source_type="file",
            stored_path="pending",
            sha256="5" * 64,
        )
        session.add(document)
        session.flush()

        target = tmp_path / "external-directory"
        target.mkdir()
        external_file = target / "secret.txt"
        external_file.write_text("secret", encoding="utf-8")
        managed_parent = get_settings().upload_dir / knowledge_base.id
        managed_parent.mkdir(parents=True, exist_ok=True)
        redirected_root = managed_parent / document.id
        try:
            redirected_root.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"当前系统不允许创建目录符号链接：{exc}")
        document.stored_path = str(redirected_root / external_file.name)

        with pytest.raises(ManagedStorageError, match="受管存储目录无效"):
            resolve_document_source(document)
        assert external_file.read_text(encoding="utf-8") == "secret"
