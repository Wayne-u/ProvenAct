from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import re
import subprocess
import sys
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...ingestion.parsing import is_supported_document
from ...persistence.database import get_session
from ...persistence.models import (
    Document,
    DocumentFolder,
    DocumentTagAssignment,
    DocumentVersion,
    IngestionJob,
    KnowledgeBase,
)
from ...persistence.vector_store import VectorStore
from ..files.schemas import (
    DocumentListRead,
    DocumentRead,
    FolderCreate,
    FolderRead,
    FolderUpdate,
    JobRead,
    WebSourceCreate,
    ZoteroCollectionRead,
    ZoteroSyncRead,
    ZoteroSyncRequest,
)
from ..files.service import (
    create_version_job,
    default_folder,
    ensure_relative_folder,
    safe_relative_path,
)
from ..files.zotero import (
    ZoteroCanceled,
    ZoteroUnavailable,
    clear_zotero_cancel,
    list_zotero_collections,
    request_zotero_cancel,
    sync_zotero_library,
)
from .capabilities import require_rag
from .folders import descendant_folder_ids
from .retrieval import retrieve
from .schemas import RetrievalDebugRequest, RetrievalTrace
from .web_sources import download_public_page as _download_public_page

settings = get_settings()
router = APIRouter(tags=["documents"])

@router.get("/knowledge-bases/{kb_id}/folders", response_model=list[FolderRead])
def list_folders(kb_id: str, session: Session = Depends(get_session)):
    if not session.get(KnowledgeBase, kb_id):
        raise HTTPException(404, "知识库不存在")
    folders = list(
        session.scalars(
            select(DocumentFolder)
            .where(
                DocumentFolder.knowledge_base_id == kb_id,
                DocumentFolder.deleted_at.is_(None),
            )
            .order_by(DocumentFolder.name)
        )
    )
    direct = dict(
        session.execute(
            select(Document.primary_folder_id, func.count())
            .where(
                Document.knowledge_base_id == kb_id,
                Document.deleted_at.is_(None),
            )
            .group_by(Document.primary_folder_id)
        ).all()
    )
    children: dict[str | None, list[str]] = {}
    for folder in folders:
        children.setdefault(folder.parent_id, []).append(folder.id)
    totals: dict[str, int] = {}

    def total_documents(folder_id: str) -> int:
        if folder_id not in totals:
            totals[folder_id] = direct.get(folder_id, 0) + sum(
                total_documents(child_id) for child_id in children.get(folder_id, [])
            )
        return totals[folder_id]

    result = []
    for folder in folders:
        result.append(
            FolderRead.model_validate(folder).model_copy(
                update={
                    "direct_document_count": direct.get(folder.id, 0),
                    "total_document_count": total_documents(folder.id),
                }
            )
        )
    return result


@router.post("/knowledge-bases/{kb_id}/folders", response_model=FolderRead, status_code=201)
def create_folder(kb_id: str, body: FolderCreate, session: Session = Depends(get_session)):
    if not session.get(KnowledgeBase, kb_id):
        raise HTTPException(404, "知识库不存在")
    if body.parent_id:
        parent = session.get(DocumentFolder, body.parent_id)
        if not parent or parent.knowledge_base_id != kb_id:
            raise HTTPException(422, "父文件夹不属于当前知识库")
    folder = DocumentFolder(
        knowledge_base_id=kb_id, parent_id=body.parent_id, name=body.name.strip()
    )
    session.add(folder)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "同级文件夹名称已存在") from exc
    return FolderRead.model_validate(folder)


@router.patch("/folders/{folder_id}", response_model=FolderRead)
def update_folder(folder_id: str, body: FolderUpdate, session: Session = Depends(get_session)):
    folder = session.get(DocumentFolder, folder_id)
    if not folder:
        raise HTTPException(404, "文件夹不存在")
    if folder.is_system and body.parent_id is not None:
        raise HTTPException(409, "系统文件夹不能移动")
    changes = body.model_dump(exclude_unset=True)
    if "parent_id" in changes and changes["parent_id"]:
        descendants = descendant_folder_ids(session, folder.knowledge_base_id, [folder.id])
        if changes["parent_id"] in descendants:
            raise HTTPException(422, "不能把文件夹移动到自身或后代中")
    for key, value in changes.items():
        setattr(folder, key, value.strip() if key == "name" and value else value)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "同级文件夹名称已存在") from exc
    return FolderRead.model_validate(folder)


@router.get("/knowledge-bases/{kb_id}/documents", response_model=DocumentListRead)
def list_documents(
    kb_id: str,
    folder_id: str | None = None,
    include_descendants: bool = True,
    source_type: str | None = None,
    status: str | None = None,
    search: str | None = None,
    tag_id: str | None = None,
    import_source_id: str | None = None,
    trash: bool = False,
    offset: int = 0,
    limit: int = 50,
    session: Session = Depends(get_session),
):
    if not session.get(KnowledgeBase, kb_id):
        raise HTTPException(404, "知识库不存在")
    query = select(Document).where(Document.knowledge_base_id == kb_id)
    query = query.where(
        Document.deleted_at.is_not(None) if trash else Document.deleted_at.is_(None)
    )
    if folder_id:
        try:
            folder_ids = (
                descendant_folder_ids(
                    session, kb_id, [folder_id], include_deleted=trash
                )
                if include_descendants
                else [folder_id]
            )
        except ValueError as exc:
            raise HTTPException(404, "文件夹不存在") from exc
        query = query.where(
            Document.primary_folder_id.in_(folder_ids)
        )
    if source_type:
        query = query.where(Document.source_type == source_type)
    if status:
        query = query.where(Document.status == status)
    if search:
        query = query.where(Document.name.contains(search.strip()))
    if tag_id:
        query = query.where(
            Document.id.in_(
                select(DocumentTagAssignment.document_id).where(
                    DocumentTagAssignment.tag_id == tag_id
                )
            )
        )
    if import_source_id:
        query = query.where(Document.import_source_id == import_source_id)
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    documents = list(
        session.scalars(
            query.order_by(Document.updated_at.desc()).offset(offset).limit(min(limit, 500))
        )
    )
    return DocumentListRead(
        items=[
            DocumentRead.model_validate(item).model_copy(
                update={
                    "version_count": session.scalar(
                        select(func.count(DocumentVersion.id)).where(
                            DocumentVersion.document_id == item.id
                        )
                    )
                    or 0
                }
            )
            for item in documents
        ],
        total=total,
        offset=offset,
        limit=min(limit, 500),
    )


async def _persist_upload(kb_id: str, upload: UploadFile) -> tuple[Path, str, int]:
    safe_name = re.sub(r"[^\w.()\-\u4e00-\u9fff]+", "_", Path(upload.filename or "file").name)
    temporary = settings.upload_dir / kb_id / f"tmp_{uuid.uuid4().hex}_{safe_name}"
    temporary.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with temporary.open("wb") as target:
        while chunk := await upload.read(1024 * 1024):
            size += len(chunk)
            if size > settings.max_upload_mb * 1024 * 1024:
                target.close()
                temporary.unlink(missing_ok=True)
                raise HTTPException(413, f"文件不能超过 {settings.max_upload_mb} MB")
            digest.update(chunk)
            target.write(chunk)
    return temporary, digest.hexdigest(), size


def _create_document_job(
    session: Session,
    kb: KnowledgeBase,
    name: str,
    source_type: str,
    source_uri: str | None,
    path: Path,
    sha256: str,
    mime_type: str | None,
    folder_ids: list[str],
) -> tuple[Document, IngestionJob | None]:
    document = Document(
        knowledge_base_id=kb.id,
        primary_folder_id=folder_ids[0] if folder_ids else None,
        name=name,
        source_type=source_type,
        source_uri=source_uri,
        stored_path="",
        sha256=sha256,
        mime_type=mime_type,
    )
    session.add(document)
    session.flush()
    job = create_version_job(
        session,
        document,
        path,
        sha256,
        path.stat().st_size,
        mime_type,
        file_name=name,
    )
    session.commit()
    return document, job


def _upload_target_folder(
    session: Session,
    kb_id: str,
    folder_id: str | None,
    relative_path: str | None,
) -> DocumentFolder:
    base = session.get(DocumentFolder, folder_id) if folder_id else default_folder(session, kb_id)
    if not base or base.knowledge_base_id != kb_id:
        raise HTTPException(422, "目标文件夹不属于当前知识库")
    if not relative_path:
        return base
    return ensure_relative_folder(session, kb_id, base.id, _upload_relative_path(relative_path))


def _upload_relative_path(value: str) -> PurePosixPath:
    try:
        return safe_relative_path(value)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _upload_name(upload: UploadFile, relative_path: str | None) -> str:
    return PurePosixPath(
        (relative_path or upload.filename or "file").replace("\\", "/")
    ).name


def _active_document(
    session: Session, kb_id: str, folder_id: str, name: str
) -> Document | None:
    return session.scalar(
        select(Document).where(
            Document.knowledge_base_id == kb_id,
            Document.primary_folder_id == folder_id,
            Document.name == name,
            Document.deleted_at.is_(None),
        )
    )


def _assert_no_upload_conflicts(
    session: Session,
    kb_id: str,
    files: list[UploadFile],
    relative_paths: list[str],
    folder_id: str | None,
) -> None:
    for index, upload in enumerate(files):
        relative_path = relative_paths[index] if relative_paths else upload.filename
        file_name = _upload_name(upload, relative_path)
        if not is_supported_document(Path(file_name)):
            continue
        target = _upload_target_folder(session, kb_id, folder_id, relative_path)
        if _active_document(session, kb_id, target.id, file_name):
            session.rollback()
            raise HTTPException(409, f"当前文件夹已存在同名资料：{file_name}")


@router.post("/knowledge-bases/{kb_id}/documents", response_model=list[JobRead], status_code=202)
async def upload_documents(
    kb_id: str,
    files: list[UploadFile] = File(...),
    folder_id: str | None = Form(default=None),
    relative_paths: list[str] = Form(default=[]),
    conflict_mode: str = Form(default="ask"),
    session: Session = Depends(get_session),
):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    await require_rag(session, kb)
    if relative_paths and len(relative_paths) != len(files):
        raise HTTPException(422, "文件与相对路径数量不一致")
    if conflict_mode not in {"ask", "replace", "copy"}:
        raise HTTPException(422, "同名处理方式无效")
    for relative_path in relative_paths:
        _upload_relative_path(relative_path)
    if conflict_mode == "ask":
        _assert_no_upload_conflicts(session, kb_id, files, relative_paths, folder_id)
    jobs = []
    skipped: list[str] = []
    for index, upload in enumerate(files):
        relative_path = relative_paths[index] if relative_paths else upload.filename
        file_name = _upload_name(upload, relative_path)
        if not is_supported_document(Path(file_name)):
            skipped.append(file_name)
            await upload.close()
            continue
        path, sha256, _size = await _persist_upload(kb_id, upload)
        target = _upload_target_folder(session, kb_id, folder_id, relative_path)
        existing = _active_document(session, kb_id, target.id, file_name)
        if existing and conflict_mode == "replace":
            job = create_version_job(
                session,
                existing,
                path,
                sha256,
                _size,
                upload.content_type or mimetypes.guess_type(path.name)[0],
                file_name=file_name,
            )
            session.commit()
            jobs.append(job)
            continue
        if existing and conflict_mode == "copy":
            stem, suffix = Path(file_name).stem, Path(file_name).suffix
            copy_number = 2
            while _active_document(session, kb_id, target.id, file_name):
                file_name = f"{stem} ({copy_number}){suffix}"
                copy_number += 1
        _document, job = _create_document_job(
            session,
            kb,
            file_name,
            "file",
            None,
            path,
            sha256,
            upload.content_type or mimetypes.guess_type(path.name)[0],
            [target.id],
        )
        if job:
            jobs.append(job)
    if skipped:
        # 通过响应头把跳过的文件告诉前端，不阻断正常文件的导入
        content = [JobRead.model_validate(job) for job in jobs]
        return JSONResponse(
            content=[item.model_dump(mode="json") for item in content],
            headers={"X-Skipped-Files": ", ".join(skipped)},
            status_code=202,
        )
    return jobs


@router.post("/knowledge-bases/{kb_id}/sources/web", response_model=JobRead, status_code=202)
async def import_web_source(
    kb_id: str, body: WebSourceCreate, session: Session = Depends(get_session)
):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    await require_rag(session, kb)
    content, final_url, mime_type = await _download_public_page(body.url)
    soup = BeautifulSoup(content, "html.parser")
    title = (
        soup.title.string.strip()
        if soup.title and soup.title.string
        else urlparse(final_url).netloc
    )
    safe = re.sub(r"[^\w\-\u4e00-\u9fff]+", "_", title)[:100] + ".html"
    temp = settings.upload_dir / kb_id / ("tmp_" + safe)
    temp.parent.mkdir(parents=True, exist_ok=True)
    temp.write_bytes(content)
    _document, job = _create_document_job(
        session,
        kb,
        title,
        "web",
        final_url,
        temp,
        hashlib.sha256(content).hexdigest(),
        mime_type,
        [
            _upload_target_folder(session, kb_id, body.folder_id, None).id,
        ],
    )
    if not job:
        raise HTTPException(409, "网页内容已存在，已加入目标文件夹")
    return job


@router.post(
    "/knowledge-bases/{kb_id}/sources/zotero",
    response_model=ZoteroSyncRead,
    status_code=202,
)
async def import_zotero_library(
    kb_id: str, body: ZoteroSyncRequest, session: Session = Depends(get_session)
):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    await require_rag(session, kb)
    try:
        return await sync_zotero_library(session, kb, body.collection_keys, body.include_unfiled)
    except ZoteroCanceled as exc:
        raise HTTPException(499, str(exc)) from exc
    except ZoteroUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    finally:
        clear_zotero_cancel(kb_id)


@router.post("/knowledge-bases/{kb_id}/sources/zotero/cancel", status_code=204)
async def cancel_zotero_sync(kb_id: str):
    request_zotero_cancel(kb_id)
    return Response(status_code=204)


@router.get("/sources/zotero/collections", response_model=list[ZoteroCollectionRead])
async def zotero_collections():
    try:
        return await list_zotero_collections()
    except ZoteroUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/documents/{document_id}/source")
def document_source(document_id: str, session: Session = Depends(get_session)):
    document = session.get(Document, document_id)
    if not document:
        raise HTTPException(404, "文档不存在")
    path = Path(document.stored_path)
    if not path.is_file():
        raise HTTPException(410, "原始资料文件不存在")
    return FileResponse(
        path,
        media_type=document.mime_type,
        filename=document.name,
        content_disposition_type="inline",
    )


@router.post("/documents/{document_id}/reveal", status_code=204)
def reveal_document(document_id: str, session: Session = Depends(get_session)):
    document = session.get(Document, document_id)
    if not document:
        raise HTTPException(404, "文档不存在")
    path = Path(document.stored_path).resolve()
    if not path.is_file():
        raise HTTPException(410, "原始资料文件不存在")
    if sys.platform == "win32":
        subprocess.Popen(["explorer.exe", f"/select,{path}"])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])
    return Response(status_code=204)


@router.get("/jobs", response_model=list[JobRead])
def list_jobs(knowledge_base_id: str | None = None, session: Session = Depends(get_session)):
    query = select(IngestionJob)
    if knowledge_base_id:
        query = query.where(IngestionJob.knowledge_base_id == knowledge_base_id)
    return list(session.scalars(query.order_by(IngestionJob.created_at.desc()).limit(500)))


@router.post("/knowledge-bases/{kb_id}/jobs/retry-failed")
async def retry_failed_jobs(kb_id: str, session: Session = Depends(get_session)):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    await require_rag(session, kb)
    documents = list(
        session.scalars(
            select(Document).where(
                Document.knowledge_base_id == kb_id,
                Document.status == "failed",
            )
        )
    )
    for document in documents:
        document.status = "queued"
        document.error = None
        session.add(IngestionJob(knowledge_base_id=kb_id, document_id=document.id))
    session.commit()
    return {"retried": len(documents)}


@router.post("/jobs/{job_id}/cancel", response_model=JobRead)
def cancel_job(job_id: str, session: Session = Depends(get_session)):
    job = session.get(IngestionJob, job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    if job.status == "canceled":
        return job
    if job.status not in {"queued", "running", "canceling"}:
        raise HTTPException(409, "只能取消队列中或运行中的任务")
    # running 任务先标记为 canceling，由工作线程在检查点转为 canceled
    job.status = "canceling" if job.status == "running" else "canceled"
    session.commit()
    return job


@router.post("/knowledge-bases/{kb_id}/optimize")
async def optimize_index(kb_id: str, session: Session = Depends(get_session)):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    await require_rag(session, kb)
    await asyncio.to_thread(VectorStore(settings.lance_dir).optimize, kb_id)
    return {"ok": True}


@router.post("/retrieval/debug", response_model=RetrievalTrace)
async def retrieval_debug(body: RetrievalDebugRequest, session: Session = Depends(get_session)):
    kb = session.get(KnowledgeBase, body.knowledge_base_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    await require_rag(session, kb)
    try:
        return await retrieve(
            session,
            body.knowledge_base_id,
            body.query,
            chat_profile_id=body.chat_profile_id,
            retrieval_folder_ids=body.retrieval_folder_ids,
            retrieval_tag_ids=body.retrieval_tag_ids,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
