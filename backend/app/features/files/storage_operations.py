from __future__ import annotations

import json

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
from .managed_storage import (
    delete_document_storage,
    delete_import_staging,
    delete_version_storage,
)
from .service import trash_documents

settings = get_settings()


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
    session.execute(delete(DocumentVersion).where(DocumentVersion.document_id == document.id))
    session.delete(document)
    delete_document_storage(document)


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
        delete_import_staging(import_session)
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
                version_document = session.get(Document, version.document_id)
                if version_document:
                    delete_version_storage(version_document, version)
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
