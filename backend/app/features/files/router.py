from __future__ import annotations

import asyncio
import json
import shutil
import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...persistence.database import SessionLocal, get_session
from ...persistence.models import (
    Document,
    DocumentFolder,
    DocumentTag,
    DocumentTagAssignment,
    DocumentVersion,
    IngestionJob,
    KnowledgeBase,
    StorageOperation,
)
from ..rag.folders import descendant_folder_ids, set_primary_folder
from ..rag.capabilities import require_rag
from .directory_import_routes import router as directory_import_router
from .managed_storage import ManagedStorageError, resolve_version_source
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
    cancel_document_ingestion,
    create_version_job,
    restore_documents,
    restore_folders,
    trash_documents,
    trash_folders,
)

settings = get_settings()
router = APIRouter(tags=["files"])
router.include_router(directory_import_router)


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
    try:
        source = resolve_version_source(document, version)
    except ManagedStorageError as exc:
        raise HTTPException(409, "文档版本存储路径无效") from exc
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
