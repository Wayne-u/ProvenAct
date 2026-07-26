from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...persistence.database import get_session
from ...persistence.models import Document, KnowledgeBase
from ..files.active_operations import (
    begin_zotero_sync,
    end_zotero_sync,
    request_zotero_cancel,
)
from ..files.managed_storage import ManagedStorageError, resolve_document_source
from ..files.schemas import (
    JobRead,
    WebSourceCreate,
    ZoteroCollectionRead,
    ZoteroSyncRead,
    ZoteroSyncRequest,
)
from ..files.zotero import (
    ZoteroCanceled,
    ZoteroUnavailable,
    list_zotero_collections,
    sync_zotero_library,
)
from .capabilities import require_rag
from .document_ingestion import create_document_job, upload_target_folder
from ..network.downloader import WebAccessError, download_public_url

settings = get_settings()
router = APIRouter(tags=["documents"])


@router.post("/knowledge-bases/{kb_id}/sources/web", response_model=JobRead, status_code=202)
async def import_web_source(
    kb_id: str, body: WebSourceCreate, session: Session = Depends(get_session)
):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    await require_rag(session, kb)
    try:
        download = await download_public_url(
            body.url,
            accepted_mime_types=frozenset(
                {"text/html", "application/xhtml+xml", "text/plain"}
            ),
            max_bytes=settings.max_upload_mb * 1024 * 1024,
        )
    except WebAccessError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    content = download.content
    final_url = download.final_url
    mime_type = download.mime_type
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
    _document, job = create_document_job(
        session,
        kb,
        title,
        "web",
        final_url,
        temp,
        hashlib.sha256(content).hexdigest(),
        mime_type,
        [upload_target_folder(session, kb_id, body.folder_id, None).id],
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
    if not begin_zotero_sync(kb_id):
        raise HTTPException(409, "该知识库已有 Zotero 同步任务")
    try:
        kb = session.get(KnowledgeBase, kb_id)
        if not kb:
            raise HTTPException(404, "知识库不存在")
        await require_rag(session, kb)
        return await sync_zotero_library(session, kb, body.collection_keys, body.include_unfiled)
    except ManagedStorageError as exc:
        raise HTTPException(409, "知识库受管存储路径无效") from exc
    except ZoteroCanceled as exc:
        raise HTTPException(499, str(exc)) from exc
    except ZoteroUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    finally:
        end_zotero_sync(kb_id)


@router.post("/knowledge-bases/{kb_id}/sources/zotero/cancel", status_code=204)
async def cancel_zotero_sync(kb_id: str):
    if not request_zotero_cancel(kb_id):
        raise HTTPException(409, "该知识库没有正在进行的 Zotero 同步任务")
    return Response(status_code=204)


@router.get("/sources/zotero/collections", response_model=list[ZoteroCollectionRead])
async def zotero_collections():
    try:
        return await list_zotero_collections()
    except ZoteroUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


def _document_source_path(document: Document) -> Path:
    try:
        path = resolve_document_source(document)
    except ManagedStorageError as exc:
        raise HTTPException(409, "资料存储路径无效") from exc
    if not path.is_file():
        raise HTTPException(410, "原始资料文件不存在")
    return path


@router.get("/documents/{document_id}/source")
def document_source(document_id: str, session: Session = Depends(get_session)):
    document = session.get(Document, document_id)
    if not document:
        raise HTTPException(404, "文档不存在")
    path = _document_source_path(document)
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
    path = _document_source_path(document).resolve()
    if sys.platform == "win32":
        subprocess.Popen(["explorer.exe", f"/select,{path}"])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])
    return Response(status_code=204)
