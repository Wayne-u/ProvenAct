from __future__ import annotations

import json
import mimetypes
import shutil
from datetime import timedelta
from pathlib import Path, PurePosixPath

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...persistence.models import (
    Document,
    DocumentFolder,
    DocumentImportEntry,
    DocumentImportSession,
    DocumentImportSource,
    DocumentTagAssignment,
    DocumentVersion,
    IngestionJob,
    StorageOperation,
    utcnow,
)
from ...persistence.vector_store import VectorStore
from ..rag.folders import descendant_folder_ids, system_folders

settings = get_settings()
TRASH_RETENTION = timedelta(days=30)
IMPORT_SESSION_TTL = timedelta(hours=24)


def safe_relative_path(value: str) -> PurePosixPath:
    raw = value.replace("\\", "/")
    path = PurePosixPath(raw)
    if (
        not raw
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in raw.split("/"))
        or (len(raw) > 2 and raw[1:3] == ":/")
    ):
        raise ValueError("目录路径无效")
    return path


def ensure_relative_folder(
    session: Session,
    knowledge_base_id: str,
    base_folder_id: str,
    relative_path: PurePosixPath,
) -> DocumentFolder:
    current = session.get(DocumentFolder, base_folder_id)
    if not current or current.knowledge_base_id != knowledge_base_id or current.deleted_at:
        raise ValueError("目标文件夹不存在")
    parts = relative_path.parts[:-1]
    if parts and parts[0] == current.name:
        parts = parts[1:]
    for name in parts:
        child = session.scalar(
            select(DocumentFolder).where(
                DocumentFolder.knowledge_base_id == knowledge_base_id,
                DocumentFolder.parent_id == current.id,
                DocumentFolder.name == name,
                DocumentFolder.deleted_at.is_(None),
            )
        )
        if not child:
            child = DocumentFolder(
                knowledge_base_id=knowledge_base_id,
                parent_id=current.id,
                name=name,
            )
            session.add(child)
            session.flush()
        current = child
    return current


def next_version_number(session: Session, document_id: str) -> int:
    current = session.scalar(
        select(func.max(DocumentVersion.version_number)).where(
            DocumentVersion.document_id == document_id
        )
    )
    return (current or 0) + 1


def create_version_job(
    session: Session,
    document: Document,
    source: Path,
    sha256: str,
    size_bytes: int,
    mime_type: str | None,
    import_session_id: str | None = None,
    file_name: str | None = None,
) -> IngestionJob:
    number = next_version_number(session, document.id)
    destination_dir = settings.upload_dir / document.knowledge_base_id / document.id / f"v{number}"
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / (file_name or source.name)
    shutil.move(source, destination)
    version = DocumentVersion(
        document_id=document.id,
        version_number=number,
        sha256=sha256,
        size_bytes=size_bytes,
        mime_type=mime_type,
        stored_path=str(destination),
        status="queued",
    )
    session.add(version)
    session.flush()
    payload = {"version_id": version.id}
    if import_session_id:
        payload["import_session_id"] = import_session_id
    job = IngestionJob(
        knowledge_base_id=document.knowledge_base_id,
        document_id=document.id,
        payload_json=json.dumps(payload),
    )
    session.add(job)
    if not session.scalar(
        select(DocumentVersion.id).where(
            DocumentVersion.document_id == document.id,
            DocumentVersion.is_active.is_(True),
        )
    ):
        document.stored_path = str(destination)
        document.sha256 = sha256
        document.mime_type = mime_type
        document.status = "queued"
    return job


def create_document_from_entry(
    session: Session,
    import_session: DocumentImportSession,
    source: DocumentImportSource,
    entry: DocumentImportEntry,
) -> Document:
    relative = safe_relative_path(entry.relative_path)
    folder = ensure_relative_folder(
        session,
        import_session.knowledge_base_id,
        import_session.folder_id,
        relative,
    )
    document = Document(
        knowledge_base_id=import_session.knowledge_base_id,
        primary_folder_id=folder.id,
        import_source_id=source.id,
        source_relative_path=relative.as_posix(),
        name=relative.name,
        source_type="file",
        source_uri=None,
        stored_path="",
        sha256=entry.sha256 or "",
        mime_type=entry.mime_type,
    )
    session.add(document)
    session.flush()
    return document


def trash_documents(session: Session, documents: list[Document]) -> None:
    now = utcnow()
    cancel_document_ingestion(session, documents, "资料已移入回收站")
    for document in documents:
        if document.deleted_at:
            continue
        document.deleted_at = now
        document.purge_after = now + TRASH_RETENTION
        session.add(
            StorageOperation(
                knowledge_base_id=document.knowledge_base_id,
                document_id=document.id,
                operation="remove_index",
            )
        )


def cancel_document_ingestion(
    session: Session, documents: list[Document], reason: str
) -> None:
    document_ids = [document.id for document in documents]
    if not document_ids:
        return
    for job in session.scalars(
        select(IngestionJob).where(
            IngestionJob.document_id.in_(document_ids),
            IngestionJob.status.in_({"queued", "running", "canceling"}),
        )
    ):
        if job.status == "queued":
            job.status = "canceled"
            job.error = reason
            job.finished_at = utcnow()
        else:
            job.status = "canceling"
    for version in session.scalars(
        select(DocumentVersion).where(
            DocumentVersion.document_id.in_(document_ids),
            DocumentVersion.status == "queued",
        )
    ):
        version.status = "canceled"
        version.error_message = reason
    for document in documents:
        if document.status == "queued":
            document.status = "canceled"
            document.error = reason


def trash_folders(session: Session, folders: list[DocumentFolder]) -> list[Document]:
    if not folders:
        return []
    knowledge_base_id = folders[0].knowledge_base_id
    folder_ids = descendant_folder_ids(
        session, knowledge_base_id, [folder.id for folder in folders]
    )
    now = utcnow()
    for folder in session.scalars(select(DocumentFolder).where(DocumentFolder.id.in_(folder_ids))):
        if folder.is_system:
            raise ValueError("系统文件夹不能删除")
        folder.deleted_at = now
        folder.purge_after = now + TRASH_RETENTION
    documents = list(
        session.scalars(
            select(Document).where(
                Document.primary_folder_id.in_(folder_ids),
                Document.deleted_at.is_(None),
            )
        )
    )
    trash_documents(session, documents)
    return documents


def restore_documents(session: Session, documents: list[Document]) -> None:
    for document in documents:
        document.deleted_at = None
        document.purge_after = None
        queued_cleanup = list(
            session.scalars(
                select(StorageOperation).where(
                    StorageOperation.document_id == document.id,
                    StorageOperation.operation == "remove_index",
                    StorageOperation.status == "queued",
                )
            )
        )
        for operation in queued_cleanup:
            operation.status = "canceled"
        if not queued_cleanup and document.status == "succeeded":
            version = session.scalar(
                select(DocumentVersion).where(
                    DocumentVersion.document_id == document.id,
                    DocumentVersion.is_active.is_(True),
                )
            )
            if version:
                version.status = "queued"
                session.add(
                    IngestionJob(
                        knowledge_base_id=document.knowledge_base_id,
                        document_id=document.id,
                        payload_json=json.dumps({"version_id": version.id}),
                    )
                )


def restore_folders(session: Session, folders: list[DocumentFolder]) -> None:
    if not folders:
        return
    ids = descendant_folder_ids(
        session,
        folders[0].knowledge_base_id,
        [folder.id for folder in folders],
        include_deleted=True,
    )
    for folder in session.scalars(select(DocumentFolder).where(DocumentFolder.id.in_(ids))):
        folder.deleted_at = None
        folder.purge_after = None
    restore_documents(
        session,
        list(session.scalars(select(Document).where(Document.primary_folder_id.in_(ids)))),
    )


def queue_expired_trash(session: Session) -> int:
    now = utcnow()
    documents = list(
        session.scalars(
            select(Document).where(
                Document.deleted_at.is_not(None),
                Document.purge_after <= now,
            )
        )
    )
    queued = 0
    for document in documents:
        exists = session.scalar(
            select(StorageOperation.id).where(
                StorageOperation.document_id == document.id,
                StorageOperation.operation == "purge_document",
                StorageOperation.status.in_({"queued", "running"}),
            )
        )
        if not exists:
            session.add(
                StorageOperation(
                    knowledge_base_id=document.knowledge_base_id,
                    document_id=document.id,
                    operation="purge_document",
                )
            )
            queued += 1
    return queued


def delete_document_records(session: Session, document: Document) -> None:
    session.execute(delete(IngestionJob).where(IngestionJob.document_id == document.id))
    session.execute(
        delete(DocumentTagAssignment).where(DocumentTagAssignment.document_id == document.id)
    )
    session.execute(
        update(DocumentImportEntry)
        .where(DocumentImportEntry.document_id == document.id)
        .values(document_id=None)
    )
    session.execute(
        update(StorageOperation)
        .where(StorageOperation.document_id == document.id)
        .values(document_id=None)
    )
    versions = list(
        session.scalars(select(DocumentVersion).where(DocumentVersion.document_id == document.id))
    )
    session.execute(delete(DocumentVersion).where(DocumentVersion.document_id == document.id))
    session.delete(document)
    for version in versions:
        path = Path(version.stored_path)
        if path.is_file():
            path.unlink()
        if version.parsed_path:
            Path(version.parsed_path).unlink(missing_ok=True)
    document_dir = settings.upload_dir / document.knowledge_base_id / document.id
    if document_dir.exists():
        shutil.rmtree(document_dir)


def cleanup_expired_import_sessions(session: Session) -> int:
    sessions = list(
        session.scalars(
            select(DocumentImportSession).where(
                DocumentImportSession.status == "preview",
                DocumentImportSession.expires_at <= utcnow(),
            )
        )
    )
    for import_session in sessions:
        for entry in session.scalars(
            select(DocumentImportEntry).where(
                DocumentImportEntry.session_id == import_session.id
            )
        ):
            if entry.staged_path:
                Path(entry.staged_path).unlink(missing_ok=True)
        import_session.status = "expired"
    return len(sessions)


def finalize_import_sessions(session: Session) -> int:
    completed = 0
    sessions = list(
        session.scalars(
            select(DocumentImportSession).where(DocumentImportSession.status == "applying")
        )
    )
    for import_session in sessions:
        summary = json.loads(import_session.summary_json or "{}")
        job_ids = summary.get("job_ids", [])
        jobs = list(session.scalars(select(IngestionJob).where(IngestionJob.id.in_(job_ids))))
        if any(job.status == "failed" for job in jobs):
            import_session.status = "partial"
            continue
        if any(job.status in {"queued", "running", "canceling"} for job in jobs):
            continue
        pending_ids = summary.get("pending_delete_ids", [])
        if pending_ids:
            trash_documents(
                session,
                list(session.scalars(select(Document).where(Document.id.in_(pending_ids)))),
            )
        source = session.get(DocumentImportSource, import_session.source_id)
        if source:
            source.last_synced_at = utcnow()
        import_session.status = "succeeded"
        completed += 1
    return completed


def queue_old_versions(session: Session, document_id: str) -> int:
    versions = list(
        session.scalars(
            select(DocumentVersion)
            .where(
                DocumentVersion.document_id == document_id,
                DocumentVersion.status == "succeeded",
                DocumentVersion.is_active.is_(False),
            )
            .order_by(DocumentVersion.version_number.desc())
        )
    )
    queued = 0
    for version in versions[4:]:
        exists = session.scalar(
            select(StorageOperation.id).where(
                StorageOperation.operation == "purge_version",
                StorageOperation.payload_json.contains(version.id),
                StorageOperation.status.in_({"queued", "running"}),
            )
        )
        if not exists:
            document = session.get(Document, document_id)
            session.add(
                StorageOperation(
                    knowledge_base_id=document.knowledge_base_id,
                    document_id=document_id,
                    operation="purge_version",
                    payload_json=json.dumps({"version_id": version.id}),
                )
            )
            queued += 1
    return queued


def process_storage_operation(session: Session, operation: StorageOperation) -> None:
    operation.status = "running"
    operation.attempts += 1
    session.commit()
    document = session.get(Document, operation.document_id) if operation.document_id else None
    store = VectorStore(settings.lance_dir)
    try:
        if operation.operation == "remove_index":
            if document:
                store.delete_document(document.knowledge_base_id, document.id)
        elif operation.operation == "purge_document":
            if document:
                store.delete_document(document.knowledge_base_id, document.id)
                operation.document_id = None
                session.flush()
                delete_document_records(session, document)
        elif operation.operation == "purge_version":
            version_id = json.loads(operation.payload_json)["version_id"]
            version = session.get(DocumentVersion, version_id)
            if version and not version.is_active:
                Path(version.stored_path).unlink(missing_ok=True)
                if version.parsed_path:
                    Path(version.parsed_path).unlink(missing_ok=True)
                session.delete(version)
        elif operation.operation == "purge_folder":
            folder_ids = json.loads(operation.payload_json).get("folder_ids", [])
            remaining = session.scalar(
                select(func.count(Document.id)).where(
                    Document.primary_folder_id.in_(folder_ids)
                )
            )
            if remaining:
                operation.status = "queued"
                session.commit()
                return
            source_ids = list(
                session.scalars(
                    select(DocumentImportSource.id).where(
                        DocumentImportSource.folder_id.in_(folder_ids)
                    )
                )
            )
            import_session_ids = set(
                session.scalars(
                    select(DocumentImportSession.id).where(
                        DocumentImportSession.folder_id.in_(folder_ids)
                    )
                )
            )
            if source_ids:
                import_session_ids.update(
                    session.scalars(
                        select(DocumentImportSession.id).where(
                            DocumentImportSession.source_id.in_(source_ids)
                        )
                    )
                )
            if import_session_ids:
                session.execute(
                    delete(DocumentImportEntry).where(
                        DocumentImportEntry.session_id.in_(import_session_ids)
                    )
                )
                session.execute(
                    delete(DocumentImportSession).where(
                        DocumentImportSession.id.in_(import_session_ids)
                    )
                )
            if source_ids:
                session.execute(
                    delete(DocumentImportSource).where(
                        DocumentImportSource.id.in_(source_ids)
                    )
                )
            folders = {
                folder.id: folder
                for folder in session.scalars(
                    select(DocumentFolder).where(DocumentFolder.id.in_(folder_ids))
                )
            }

            def folder_depth(folder: DocumentFolder) -> int:
                depth = 0
                parent_id = folder.parent_id
                while parent_id in folders:
                    depth += 1
                    parent_id = folders[parent_id].parent_id
                return depth

            for folder in sorted(folders.values(), key=folder_depth, reverse=True):
                session.delete(folder)
                session.flush()
        operation.status = "succeeded"
        operation.error = None
        operation.finished_at = utcnow()
        session.commit()
    except Exception as exc:
        session.rollback()
        operation = session.get(StorageOperation, operation.id)
        operation.status = "queued" if operation.attempts < 5 else "failed"
        operation.error = str(exc).splitlines()[-1][:500]
        session.commit()
        raise


def guess_mime(path: str) -> str | None:
    return mimetypes.guess_type(path)[0]


def default_folder(session: Session, knowledge_base_id: str) -> DocumentFolder:
    return system_folders(session, knowledge_base_id)["unfiled"]
