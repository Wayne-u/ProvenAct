from __future__ import annotations

import hashlib
import json
import uuid
from datetime import timezone
from pathlib import Path, PurePosixPath

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...ingestion.parsing import is_supported_document
from ...persistence.database import get_session
from ...persistence.models import (
    Document,
    DocumentFolder,
    DocumentImportEntry,
    DocumentImportSession,
    DocumentImportSource,
    KnowledgeBase,
    utcnow,
)
from ..rag.capabilities import require_rag
from .managed_storage import (
    ManagedStorageError,
    delete_import_staged_file,
    delete_import_staging,
    resolve_import_staged_file,
)
from .service import (
    IMPORT_SESSION_TTL,
    create_document_from_entry,
    create_version_job,
    default_folder,
    ensure_relative_folder,
    guess_mime,
    safe_relative_path,
)

settings = get_settings()
router = APIRouter(tags=["files"])


async def _stage_upload(upload: UploadFile, destination: Path) -> tuple[str, int]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with destination.open("wb") as target:
        while chunk := await upload.read(1024 * 1024):
            size += len(chunk)
            if size > settings.upload_max_mb * 1024 * 1024:
                destination.unlink(missing_ok=True)
                raise HTTPException(413, f"文件不能超过 {settings.upload_max_mb} MB")
            digest.update(chunk)
            target.write(chunk)
    await upload.close()
    return digest.hexdigest(), size


def _import_entries(session: Session, import_session_id: str) -> list[DocumentImportEntry]:
    return list(
        session.scalars(
            select(DocumentImportEntry).where(
                DocumentImportEntry.session_id == import_session_id
            )
        )
    )


async def _stage_import_entries(
    session: Session,
    import_session: DocumentImportSession,
    files: list[UploadFile],
    paths: list[PurePosixPath],
    existing: dict[str, Document],
) -> set[str]:
    staging = settings.upload_dir / ".staging" / import_session.id
    seen: set[str] = set()
    total_size = 0
    for upload, relative in zip(files, paths, strict=True):
        relative_value = relative.as_posix()
        seen.add(relative_value)
        if not is_supported_document(Path(relative.name)):
            session.add(
                DocumentImportEntry(
                    session_id=import_session.id,
                    relative_path=relative_value,
                    change_type="unsupported",
                )
            )
            await upload.close()
            continue
        staged = staging / f"{uuid.uuid4().hex}{relative.suffix}"
        digest, size = await _stage_upload(upload, staged)
        total_size += size
        if total_size > settings.import_max_mb * 1024 * 1024:
            delete_import_staging(import_session)
            raise HTTPException(413, f"目录不能超过 {settings.import_max_mb} MB")
        old = existing.get(relative_value)
        change = "unchanged" if old and old.sha256 == digest else "updated" if old else "new"
        session.add(
            DocumentImportEntry(
                session_id=import_session.id,
                document_id=old.id if old else None,
                relative_path=relative_value,
                change_type=change,
                sha256=digest,
                size_bytes=size,
                mime_type=upload.content_type or guess_mime(relative.name),
                staged_path=str(staged),
            )
        )
    session.flush()
    return seen


def _reconcile_missing_entries(
    session: Session,
    import_session: DocumentImportSession,
    existing: dict[str, Document],
    seen: set[str],
) -> None:
    missing = [document for path, document in existing.items() if path not in seen]
    missing_by_hash: dict[str, list[Document]] = {}
    new_by_hash: dict[str, list[DocumentImportEntry]] = {}
    for document in missing:
        missing_by_hash.setdefault(document.sha256, []).append(document)
    for entry in _import_entries(session, import_session.id):
        if entry.change_type == "new":
            new_by_hash.setdefault(entry.sha256 or "", []).append(entry)
    renamed_ids: set[str] = set()
    for digest, candidates in new_by_hash.items():
        old_candidates = missing_by_hash.get(digest, [])
        if len(candidates) == 1 and len(old_candidates) == 1:
            entry = candidates[0]
            old = old_candidates[0]
            entry.change_type = "renamed"
            entry.document_id = old.id
            entry.previous_path = old.source_relative_path
            renamed_ids.add(old.id)
    for document in missing:
        if document.id not in renamed_ids:
            session.add(
                DocumentImportEntry(
                    session_id=import_session.id,
                    document_id=document.id,
                    relative_path=document.source_relative_path or document.name,
                    change_type="deleted",
                    sha256=document.sha256,
                )
            )


@router.post("/knowledge-bases/{kb_id}/directory-imports/preview", status_code=201)
async def preview_directory_import(
    kb_id: str,
    files: list[UploadFile] = File(...),
    relative_paths: list[str] = Form(...),
    folder_id: str | None = Form(default=None),
    source_id: str | None = Form(default=None),
    session: Session = Depends(get_session),
):
    if len(files) != len(relative_paths):
        raise HTTPException(422, "文件与相对路径数量不一致")
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    await require_rag(session, kb)
    target = session.get(DocumentFolder, folder_id) if folder_id else default_folder(session, kb_id)
    source = session.get(DocumentImportSource, source_id) if source_id else None
    if not target or target.knowledge_base_id != kb_id:
        raise HTTPException(422, "目标文件夹不存在")
    if source_id and (not source or source.knowledge_base_id != kb_id):
        raise HTTPException(404, "目录来源不存在")
    try:
        paths = [safe_relative_path(value) for value in relative_paths]
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    root_name = paths[0].parts[0]
    if any(path.parts[0] != root_name for path in paths):
        raise HTTPException(422, "一次只能同步一个目录")
    if not source:
        source = session.scalar(
            select(DocumentImportSource).where(
                DocumentImportSource.knowledge_base_id == kb_id,
                DocumentImportSource.name == root_name,
            )
        )
    import_session = DocumentImportSession(
        knowledge_base_id=kb_id,
        source_id=source.id if source else None,
        folder_id=target.id,
        root_name=root_name,
        expires_at=utcnow() + IMPORT_SESSION_TTL,
    )
    session.add(import_session)
    session.flush()
    existing = (
        {
            document.source_relative_path: document
            for document in session.scalars(
                select(Document).where(
                    Document.import_source_id == source.id,
                    Document.deleted_at.is_(None),
                )
            )
        }
        if source
        else {}
    )
    seen = await _stage_import_entries(session, import_session, files, paths, existing)
    _reconcile_missing_entries(session, import_session, existing, seen)
    session.flush()
    entries = _import_entries(session, import_session.id)
    summary: dict[str, int] = {}
    for entry in entries:
        summary[entry.change_type] = summary.get(entry.change_type, 0) + 1
    import_session.summary_json = json.dumps(summary)
    session.commit()
    return {
        "id": import_session.id,
        "source_id": import_session.source_id,
        "root_name": root_name,
        "summary": summary,
        "entries": [
            {
                "relative_path": entry.relative_path,
                "previous_path": entry.previous_path,
                "change_type": entry.change_type,
                "size_bytes": entry.size_bytes,
            }
            for entry in entries
        ],
        "expires_at": import_session.expires_at,
    }


def _import_source(
    session: Session, import_session: DocumentImportSession
) -> DocumentImportSource:
    source = (
        session.get(DocumentImportSource, import_session.source_id)
        if import_session.source_id
        else None
    )
    if not source:
        source = session.scalar(
            select(DocumentImportSource).where(
                DocumentImportSource.knowledge_base_id == import_session.knowledge_base_id,
                DocumentImportSource.name == import_session.root_name,
            )
        )
    if not source:
        source = DocumentImportSource(
            knowledge_base_id=import_session.knowledge_base_id,
            folder_id=import_session.folder_id,
            name=import_session.root_name,
        )
        session.add(source)
        session.flush()
    return source


def _apply_import_entry(
    session: Session,
    import_session: DocumentImportSession,
    source: DocumentImportSource,
    entry: DocumentImportEntry,
    staged: Path | None,
) -> tuple[str | None, str | None]:
    if entry.change_type in {"unsupported", "unchanged"}:
        delete_import_staged_file(import_session, entry.staged_path)
        return None, None
    if entry.change_type == "deleted":
        return None, entry.document_id
    if entry.change_type == "renamed":
        document = session.get(Document, entry.document_id)
        relative = safe_relative_path(entry.relative_path)
        if document:
            document.source_relative_path = relative.as_posix()
            document.name = relative.name
            document.primary_folder_id = ensure_relative_folder(
                session,
                import_session.knowledge_base_id,
                import_session.folder_id,
                relative,
            ).id
        delete_import_staged_file(import_session, entry.staged_path)
        return None, None
    document = session.get(Document, entry.document_id) if entry.document_id else None
    if not document:
        document = create_document_from_entry(session, import_session, source, entry)
        entry.document_id = document.id
    else:
        document.import_source_id = source.id
        document.source_relative_path = entry.relative_path
    if staged is None or not staged.is_file():
        raise HTTPException(410, f"暂存文件不存在：{entry.relative_path}")
    job = create_version_job(
        session,
        document,
        staged,
        entry.sha256 or "",
        entry.size_bytes,
        entry.mime_type,
        import_session.id,
        safe_relative_path(entry.relative_path).name,
    )
    return job.id, None


@router.post("/directory-imports/{import_session_id}/apply", status_code=202)
async def apply_directory_import(
    import_session_id: str,
    session: Session = Depends(get_session),
):
    import_session = session.get(DocumentImportSession, import_session_id)
    if not import_session or import_session.status != "preview":
        raise HTTPException(409, "导入预览已失效")
    kb = session.get(KnowledgeBase, import_session.knowledge_base_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    await require_rag(session, kb)
    expires_at = import_session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= utcnow():
        raise HTTPException(410, "导入预览已过期")
    source = _import_source(session, import_session)
    import_session.source_id = source.id
    entries = _import_entries(session, import_session.id)
    try:
        staged_files = {
            entry.id: resolve_import_staged_file(import_session, entry.staged_path)
            for entry in entries
            if entry.change_type not in {"unsupported", "unchanged", "deleted", "renamed"}
        }
    except ManagedStorageError as exc:
        raise HTTPException(409, "目录导入暂存路径无效") from exc
    job_ids: list[str] = []
    pending_delete_ids: list[str] = []
    for entry in entries:
        job_id, pending_delete_id = _apply_import_entry(
            session, import_session, source, entry, staged_files.get(entry.id)
        )
        if job_id:
            job_ids.append(job_id)
        if pending_delete_id:
            pending_delete_ids.append(pending_delete_id)
    import_session.status = "applying"
    import_session.applied_at = utcnow()
    import_session.summary_json = json.dumps(
        {
            **json.loads(import_session.summary_json or "{}"),
            "job_ids": job_ids,
            "pending_delete_ids": pending_delete_ids,
        }
    )
    delete_import_staging(import_session)
    session.commit()
    return {"id": import_session.id, "status": import_session.status, "job_ids": job_ids}


@router.delete("/directory-imports/{import_session_id}", status_code=204)
def cancel_directory_import(
    import_session_id: str,
    session: Session = Depends(get_session),
):
    import_session = session.get(DocumentImportSession, import_session_id)
    if not import_session:
        raise HTTPException(404, "导入会话不存在")
    if import_session.status != "preview":
        raise HTTPException(409, "只能取消尚未应用的导入预览")
    delete_import_staging(import_session)
    import_session.status = "canceled"
    session.commit()
    return Response(status_code=204)


@router.get("/directory-imports/{import_session_id}")
def read_directory_import(
    import_session_id: str,
    session: Session = Depends(get_session),
):
    import_session = session.get(DocumentImportSession, import_session_id)
    if not import_session:
        raise HTTPException(404, "导入会话不存在")
    return {
        "id": import_session.id,
        "status": import_session.status,
        "summary": json.loads(import_session.summary_json or "{}"),
        "created_at": import_session.created_at,
        "expires_at": import_session.expires_at,
    }
