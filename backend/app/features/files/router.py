from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import uuid
from datetime import timezone
from pathlib import Path, PurePosixPath

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...ingestion.parsing import is_supported_document
from ...persistence.database import SessionLocal, get_session
from ...persistence.models import (
    Document,
    DocumentFolder,
    DocumentImportEntry,
    DocumentImportSession,
    DocumentImportSource,
    DocumentTag,
    DocumentTagAssignment,
    DocumentVersion,
    IngestionJob,
    KnowledgeBase,
    StorageOperation,
    utcnow,
)
from ..rag.folders import descendant_folder_ids, set_primary_folder
from ..rag.capabilities import require_rag
from .schemas import (
    DocumentMoveBulk,
    DocumentVersionRead,
    JobRead,
    TagBulk,
    TagCreate,
    TagRead,
    TrashBulk,
)
from .service import (
    IMPORT_SESSION_TTL,
    cancel_document_ingestion,
    create_document_from_entry,
    create_version_job,
    default_folder,
    ensure_relative_folder,
    guess_mime,
    restore_documents,
    restore_folders,
    safe_relative_path,
    trash_documents,
    trash_folders,
)

settings = get_settings()
router = APIRouter(tags=["files"])


@router.get("/jobs/events")
async def job_events(knowledge_base_id: str):
    async def events():
        previous = ""
        while True:
            with SessionLocal() as session:
                jobs = list(
                    session.scalars(
                        select(IngestionJob)
                        .where(IngestionJob.knowledge_base_id == knowledge_base_id)
                        .order_by(IngestionJob.updated_at.desc())
                        .limit(200)
                    )
                )
                payload = json.dumps(
                    [JobRead.model_validate(job).model_dump(mode="json") for job in jobs],
                    ensure_ascii=False,
                )
            if payload != previous:
                previous = payload
                yield f"event: jobs\ndata: {payload}\n\n"
            await asyncio.sleep(0.75)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _documents(session: Session, document_ids: list[str]) -> list[Document]:
    ids = list(dict.fromkeys(document_ids))
    documents = list(session.scalars(select(Document).where(Document.id.in_(ids))))
    if len(documents) != len(ids):
        raise HTTPException(404, "部分资料不存在")
    return documents


def _folders(session: Session, folder_ids: list[str]) -> list[DocumentFolder]:
    ids = list(dict.fromkeys(folder_ids))
    folders = list(session.scalars(select(DocumentFolder).where(DocumentFolder.id.in_(ids))))
    if len(folders) != len(ids):
        raise HTTPException(404, "部分文件夹不存在")
    return folders


@router.get("/knowledge-bases/{kb_id}/document-ids", response_model=list[str])
def list_document_ids(
    kb_id: str,
    folder_id: str | None = None,
    tag_id: str | None = None,
    search: str | None = None,
    trash: bool = False,
    session: Session = Depends(get_session),
):
    query = select(Document.id).where(
        Document.knowledge_base_id == kb_id,
        Document.deleted_at.is_not(None) if trash else Document.deleted_at.is_(None),
    )
    if folder_id and not trash:
        try:
            folder_ids = descendant_folder_ids(session, kb_id, [folder_id])
        except ValueError as exc:
            raise HTTPException(404, "文件夹不存在") from exc
        query = query.where(Document.primary_folder_id.in_(folder_ids))
    if tag_id:
        query = query.where(
            Document.id.in_(
                select(DocumentTagAssignment.document_id).where(
                    DocumentTagAssignment.tag_id == tag_id
                )
            )
        )
    if search:
        query = query.where(Document.name.contains(search.strip()))
    return list(session.scalars(query.order_by(Document.id)))


@router.post("/documents/move", status_code=204)
def move_documents(body: DocumentMoveBulk, session: Session = Depends(get_session)):
    documents = _documents(session, body.document_ids)
    try:
        set_primary_folder(session, documents, body.folder_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return Response(status_code=204)


@router.get("/knowledge-bases/{kb_id}/tags", response_model=list[TagRead])
def list_tags(kb_id: str, session: Session = Depends(get_session)):
    tags = list(
        session.scalars(
            select(DocumentTag)
            .where(DocumentTag.knowledge_base_id == kb_id)
            .order_by(DocumentTag.name)
        )
    )
    counts = dict(
        session.execute(
            select(DocumentTagAssignment.tag_id, func.count())
            .join(Document, Document.id == DocumentTagAssignment.document_id)
            .where(Document.deleted_at.is_(None))
            .group_by(DocumentTagAssignment.tag_id)
        ).all()
    )
    return [
        TagRead.model_validate(tag).model_copy(
            update={"document_count": counts.get(tag.id, 0)}
        )
        for tag in tags
    ]


@router.post("/knowledge-bases/{kb_id}/tags", response_model=TagRead, status_code=201)
def create_tag(kb_id: str, body: TagCreate, session: Session = Depends(get_session)):
    if not session.get(KnowledgeBase, kb_id):
        raise HTTPException(404, "知识库不存在")
    tag = DocumentTag(
        knowledge_base_id=kb_id,
        name=body.name.strip(),
        color=body.color,
    )
    session.add(tag)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "标签名称已存在") from exc
    return TagRead.model_validate(tag)


@router.delete("/tags/{tag_id}", status_code=204)
def delete_tag(tag_id: str, session: Session = Depends(get_session)):
    tag = session.get(DocumentTag, tag_id)
    if not tag:
        raise HTTPException(404, "标签不存在")
    session.execute(
        delete(DocumentTagAssignment).where(DocumentTagAssignment.tag_id == tag.id)
    )
    session.delete(tag)
    session.commit()
    return Response(status_code=204)


@router.post("/documents/tags", status_code=204)
def update_document_tags(body: TagBulk, session: Session = Depends(get_session)):
    documents = _documents(session, body.document_ids)
    kb_ids = {document.knowledge_base_id for document in documents}
    requested_tag_ids = set(body.add_tag_ids + body.remove_tag_ids)
    tags = list(
        session.scalars(
            select(DocumentTag).where(DocumentTag.id.in_(requested_tag_ids))
        )
    )
    if len(tags) != len(requested_tag_ids):
        raise HTTPException(404, "部分标签不存在")
    if tags and ({tag.knowledge_base_id for tag in tags} != kb_ids):
        raise HTTPException(422, "标签不属于当前知识库")
    if body.remove_tag_ids:
        session.execute(
            delete(DocumentTagAssignment).where(
                DocumentTagAssignment.document_id.in_(body.document_ids),
                DocumentTagAssignment.tag_id.in_(body.remove_tag_ids),
            )
        )
    existing = {
        (item.document_id, item.tag_id)
        for item in session.scalars(
            select(DocumentTagAssignment).where(
                DocumentTagAssignment.document_id.in_(body.document_ids),
                DocumentTagAssignment.tag_id.in_(body.add_tag_ids),
            )
        )
    }
    session.add_all(
        DocumentTagAssignment(document_id=document.id, tag_id=tag_id)
        for document in documents
        for tag_id in body.add_tag_ids
        if (document.id, tag_id) not in existing
    )
    session.commit()
    return Response(status_code=204)


@router.get("/documents/{document_id}/versions", response_model=list[DocumentVersionRead])
def list_document_versions(document_id: str, session: Session = Depends(get_session)):
    if not session.get(Document, document_id):
        raise HTTPException(404, "资料不存在")
    return list(
        session.scalars(
            select(DocumentVersion)
            .where(DocumentVersion.document_id == document_id)
            .order_by(DocumentVersion.version_number.desc())
        )
    )


@router.post("/documents/{document_id}/versions/{version_id}/restore", status_code=202)
async def restore_document_version(
    document_id: str,
    version_id: str,
    session: Session = Depends(get_session),
):
    document = session.get(Document, document_id)
    version = session.get(DocumentVersion, version_id)
    if not document or not version or version.document_id != document.id:
        raise HTTPException(404, "文档版本不存在")
    kb = session.get(KnowledgeBase, document.knowledge_base_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    await require_rag(session, kb)
    source = Path(version.stored_path)
    if not source.is_file():
        raise HTTPException(410, "该版本原文件不存在")
    temporary = settings.upload_dir / document.knowledge_base_id / f"restore-{uuid.uuid4().hex}{source.suffix}"
    temporary.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, temporary)
    job = create_version_job(
        session,
        document,
        temporary,
        version.sha256,
        version.size_bytes,
        version.mime_type,
        file_name=source.name,
    )
    session.commit()
    return {"job_id": job.id}


@router.post("/trash", status_code=204)
def move_to_trash(body: TrashBulk, session: Session = Depends(get_session)):
    documents = _documents(session, body.document_ids) if body.document_ids else []
    folders = _folders(session, body.folder_ids)
    trash_documents(session, documents)
    try:
        trash_folders(session, folders)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return Response(status_code=204)


@router.get("/knowledge-bases/{kb_id}/trash/folders")
def list_trashed_folders(kb_id: str, session: Session = Depends(get_session)):
    folders = list(
        session.scalars(
            select(DocumentFolder)
            .where(
                DocumentFolder.knowledge_base_id == kb_id,
                DocumentFolder.deleted_at.is_not(None),
            )
            .order_by(DocumentFolder.deleted_at.desc())
        )
    )
    return [
        {
            "id": folder.id,
            "name": folder.name,
            "parent_id": folder.parent_id,
            "deleted_at": folder.deleted_at,
            "purge_after": folder.purge_after,
        }
        for folder in folders
    ]


@router.post("/trash/restore", status_code=204)
def restore_from_trash(body: TrashBulk, session: Session = Depends(get_session)):
    documents = _documents(session, body.document_ids) if body.document_ids else []
    folders = _folders(session, body.folder_ids)
    restore_folders(session, folders)
    restore_documents(session, documents)
    session.commit()
    return Response(status_code=204)


@router.post("/trash/purge", status_code=202)
def purge_trash(body: TrashBulk, session: Session = Depends(get_session)):
    documents = _documents(session, body.document_ids) if body.document_ids else []
    if body.folder_ids:
        folders = _folders(session, body.folder_ids)
        folder_ids = descendant_folder_ids(
            session,
            folders[0].knowledge_base_id,
            [folder.id for folder in folders],
            include_deleted=True,
        )
        ids = list(
            session.scalars(
                select(Document.id).where(Document.primary_folder_id.in_(folder_ids))
            )
        )
        documents.extend(_documents(session, ids) if ids else [])
    for document in {item.id: item for item in documents}.values():
        if not document.deleted_at:
            raise HTTPException(409, "只能永久删除回收站中的资料")
        cancel_document_ingestion(session, [document], "资料已永久删除")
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
    if body.folder_ids:
        pending_folder_purge = session.scalar(
            select(StorageOperation.id).where(
                StorageOperation.operation == "purge_folder",
                StorageOperation.status.in_({"queued", "running"}),
                StorageOperation.payload_json.contains(folders[0].id),
            )
        )
        if not pending_folder_purge:
            session.add(
                StorageOperation(
                    knowledge_base_id=folders[0].knowledge_base_id,
                    operation="purge_folder",
                    payload_json=json.dumps({"folder_ids": list(folder_ids)}),
                )
            )
    session.commit()
    return {"queued": len(documents)}


async def _stage_upload(upload: UploadFile, destination: Path) -> tuple[str, int]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with destination.open("wb") as target:
        while chunk := await upload.read(1024 * 1024):
            size += len(chunk)
            if size > settings.max_upload_mb * 1024 * 1024:
                destination.unlink(missing_ok=True)
                raise HTTPException(413, f"文件不能超过 {settings.max_upload_mb} MB")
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
        if total_size > settings.max_import_mb * 1024 * 1024:
            shutil.rmtree(staging, ignore_errors=True)
            raise HTTPException(413, f"目录不能超过 {settings.max_import_mb} MB")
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
    paths: list[PurePosixPath] = []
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
    existing = {
        document.source_relative_path: document
        for document in session.scalars(
            select(Document).where(
                Document.import_source_id == source.id,
                Document.deleted_at.is_(None),
            )
        )
    } if source else {}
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
) -> tuple[str | None, str | None]:
    if entry.change_type in {"unsupported", "unchanged"}:
        if entry.staged_path:
            Path(entry.staged_path).unlink(missing_ok=True)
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
        if entry.staged_path:
            Path(entry.staged_path).unlink(missing_ok=True)
        return None, None
    document = session.get(Document, entry.document_id) if entry.document_id else None
    if not document:
        document = create_document_from_entry(session, import_session, source, entry)
        entry.document_id = document.id
    else:
        document.import_source_id = source.id
        document.source_relative_path = entry.relative_path
    staged = Path(entry.staged_path or "")
    if not staged.is_file():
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
    job_ids: list[str] = []
    pending_delete_ids: list[str] = []
    for entry in _import_entries(session, import_session.id):
        job_id, pending_delete_id = _apply_import_entry(
            session, import_session, source, entry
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
    for entry in session.scalars(
        select(DocumentImportEntry).where(DocumentImportEntry.session_id == import_session.id)
    ):
        if entry.staged_path:
            Path(entry.staged_path).unlink(missing_ok=True)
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
