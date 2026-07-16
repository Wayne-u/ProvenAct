from __future__ import annotations

import json
import mimetypes
import shutil
from datetime import timedelta
from pathlib import Path, PurePosixPath

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...persistence.models import (
    Document,
    DocumentFolder,
    DocumentImportEntry,
    DocumentImportSession,
    DocumentImportSource,
    DocumentVersion,
    IngestionJob,
    StorageOperation,
    utcnow,
)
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


def guess_mime(path: str) -> str | None:
    return mimetypes.guess_type(path)[0]


def default_folder(session: Session, knowledge_base_id: str) -> DocumentFolder:
    return system_folders(session, knowledge_base_id)["unfiled"]
