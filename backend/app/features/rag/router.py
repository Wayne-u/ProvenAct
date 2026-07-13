from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import ipaddress
import json
import logging
import mimetypes
import re
import shutil
import socket
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...config import get_settings
from ...database import SessionLocal, get_session
from ...model_client import ModelClient
from ..models.providers import provider_adapter
from ...models import (
    Conversation,
    Document,
    DocumentFolder,
    DocumentImportEntry,
    DocumentImportSession,
    DocumentImportSource,
    DocumentTag,
    DocumentTagAssignment,
    DocumentVersion,
    EvaluationCase,
    EvaluationDataset,
    EvaluationRun,
    EvaluationResult,
    IngestionJob,
    KnowledgeBase,
    Message,
    ModelProfile,
    StorageOperation,
    utcnow,
)
from ..agent.models import AgentEvent, AgentTask, AgentToolExecution
from .retrieval import retrieve
from ...schemas import (
    ChatRequest,
    ConversationCreate,
    ConversationRead,
    ConversationUpdate,
    DocumentRead,
    DocumentListRead,
    DocumentBulk,
    EvaluationCaseCreate,
    EvaluationCaseUpdate,
    EvaluationDatasetCreate,
    EvaluationDatasetRead,
    EvaluationRunRead,
    EvaluationRunCreate,
    EvaluationResultReview,
    FolderCreate,
    FolderMembershipBulk,
    FolderRead,
    FolderUpdate,
    HealthRead,
    JobRead,
    KnowledgeBaseCreate,
    KnowledgeBaseRead,
    KnowledgeBaseUpdate,
    MessageRead,
    ModelProfileCreate,
    ModelProfileRead,
    ModelProfileUpdate,
    RetrievalDebugRequest,
    RetrievalTrace,
    WebSourceCreate,
    ZoteroCollectionRead,
    ZoteroSyncRequest,
    ZoteroSyncRead,
)

from ...security import delete_api_key, read_api_key, save_api_key
from ...vector_store import VectorStore
from ...parsing import is_supported_document
from ...zotero_sync import (
    ZoteroCanceled,
    ZoteroUnavailable,
    clear_zotero_cancel,
    list_zotero_collections,
    request_zotero_cancel,
    sync_zotero_library,
)
from .folders import (
    add_memberships,
    descendant_folder_ids,
    set_primary_folder,
    system_folders,
)
from ..files.service import create_version_job, trash_documents, trash_folders

logger = logging.getLogger(__name__)


settings = get_settings()
router = APIRouter()


async def _assert_public_web_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise HTTPException(422, "只支持有效的 HTTP/HTTPS URL")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        addresses = await asyncio.to_thread(
            socket.getaddrinfo, parsed.hostname, port, type=socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise HTTPException(422, "无法解析网页域名") from exc
    try:
        ipaddress.ip_address(parsed.hostname)
        literal_ip = True
    except ValueError:
        literal_ip = False
    proxy_fake_ip = ipaddress.ip_network("198.18.0.0/15")
    if not addresses or any(
        not (ip.is_global or (not literal_ip and ip in proxy_fake_ip))
        for item in addresses
        if (ip := ipaddress.ip_address(item[4][0]))
    ):
        raise HTTPException(422, "禁止导入本机或内网地址")


async def _download_public_page(url: str) -> tuple[bytes, str, str]:
    limit = settings.max_upload_mb * 1024 * 1024
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; LocalRAG/1.0; +https://localhost)",
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
    }
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False, headers=headers) as client:
            for _ in range(6):
                await _assert_public_web_url(url)
                async with client.stream("GET", url) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise HTTPException(422, "网页重定向无效")
                        url = urljoin(url, location)
                        continue
                    response.raise_for_status()
                    mime_type = response.headers.get("content-type", "text/html").split(";", 1)[0]
                    if mime_type not in {"text/html", "application/xhtml+xml", "text/plain"}:
                        raise HTTPException(422, f"该 URL 不是可导入的网页（{mime_type}）")
                    chunks = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > limit:
                            raise HTTPException(413, "网页内容过大")
                        chunks.append(chunk)
                    return b"".join(chunks), str(response.url), mime_type
            raise HTTPException(422, "网页重定向次数过多")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(422, f"网页返回 HTTP {exc.response.status_code}，无法抓取") from exc
    except httpx.RequestError as exc:
        raise HTTPException(502, f"网页连接失败：{exc.__class__.__name__}") from exc


def _default_profile(session: Session, kind: str) -> ModelProfile:
    profile = session.scalar(
        select(ModelProfile).where(ModelProfile.kind == kind, ModelProfile.is_default.is_(True))
    )
    if not profile:
        raise HTTPException(409, f"尚未配置默认 {kind} 模型")
    return profile


@router.get("/health", response_model=HealthRead)
async def health(session: Session = Depends(get_session)) -> HealthRead:
    database_ok = bool(session.scalar(text("SELECT 1")))
    chat = _default_profile(session, "chat")
    embedding = _default_profile(session, "embedding")
    local_chat = session.scalar(
        select(ModelProfile).where(
            ModelProfile.kind == "chat", ModelProfile.base_url.contains(":11434")
        )
    )
    ollama_ok = False
    if local_chat:
        try:
            async with httpx.AsyncClient(timeout=2) as client:
                response = await client.get(local_chat.base_url.rstrip("/") + "/models")
                ollama_ok = response.is_success
        except httpx.HTTPError:
            pass
    return HealthRead(
        status="ok" if database_ok else "error",
        database=database_ok,
        ollama=ollama_ok,
        chat_model=chat.model,
        embedding_model=embedding.model,
    )


@router.get("/model-profiles", response_model=list[ModelProfileRead])
def list_profiles(session: Session = Depends(get_session)):
    return list(
        session.scalars(select(ModelProfile).order_by(ModelProfile.kind, ModelProfile.name))
    )


@router.get("/local-models")
async def list_local_models(session: Session = Depends(get_session)):
    profile = session.scalar(select(ModelProfile).where(ModelProfile.base_url.contains(":11434")))
    if not profile:
        return []
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get(profile.base_url.rstrip("/") + "/models")
        response.raise_for_status()
    return [item["id"] for item in response.json().get("data", [])]


@router.get("/model-profiles/{profile_id}/api-key")
def get_profile_api_key(profile_id: str, session: Session = Depends(get_session)):
    profile = session.get(ModelProfile, profile_id)
    if not profile:
        raise HTTPException(404, "模型配置不存在")
    return {"api_key": read_api_key(profile.api_key_ref) if profile.api_key_ref else ""}


@router.post("/model-profiles", response_model=ModelProfileRead, status_code=201)
def create_profile(body: ModelProfileCreate, session: Session = Depends(get_session)):
    if body.kind == "embedding" and not body.dimensions:
        raise HTTPException(422, "Embedding 配置必须指定向量维度")
    values = body.model_dump(exclude={"api_key"})
    if body.kind == "chat" and not values.get("context_window"):
        values["context_window"] = 12000 if body.provider == "ollama" else 200000
    values["base_url"] = provider_adapter(body.provider, body.base_url).normalize_base_url(
        body.base_url
    )
    profile = ModelProfile(**values)
    session.add(profile)
    session.flush()
    api_key = body.api_key.strip() if body.api_key else ""
    if api_key:
        profile.api_key_ref = profile.id
        save_api_key(profile.id, api_key)
    if body.is_default:
        session.execute(
            update(ModelProfile)
            .where(ModelProfile.kind == body.kind, ModelProfile.id != profile.id)
            .values(is_default=False)
        )
    session.commit()
    return profile


@router.patch("/model-profiles/{profile_id}", response_model=ModelProfileRead)
def update_profile(
    profile_id: str,
    body: ModelProfileUpdate,
    session: Session = Depends(get_session),
):
    profile = session.get(ModelProfile, profile_id)
    if not profile:
        raise HTTPException(404, "模型配置不存在")
    changes = body.model_dump(exclude_unset=True, exclude={"api_key"})
    provider = changes.get("provider", profile.provider)
    base_url = changes.get("base_url", profile.base_url)
    changes["base_url"] = provider_adapter(provider, base_url).normalize_base_url(base_url)
    for key, value in changes.items():
        setattr(profile, key, value)
    if body.api_key is not None and body.api_key.strip():
        profile.api_key_ref = profile.id
        save_api_key(profile.id, body.api_key.strip())
    session.commit()
    return profile


@router.post("/model-profiles/{profile_id}/default", response_model=ModelProfileRead)
def set_default_profile(profile_id: str, session: Session = Depends(get_session)):
    profile = session.get(ModelProfile, profile_id)
    if not profile:
        raise HTTPException(404, "模型配置不存在")
    session.execute(
        update(ModelProfile).where(ModelProfile.kind == profile.kind).values(is_default=False)
    )
    profile.is_default = True
    session.commit()
    return profile


@router.post("/model-profiles/{profile_id}/test")
async def test_profile(profile_id: str, session: Session = Depends(get_session)):
    profile = session.get(ModelProfile, profile_id)
    if not profile:
        raise HTTPException(404, "模型配置不存在")
    try:
        if profile.kind == "embedding":
            vector = (await ModelClient(profile).embeddings(["连接测试"]))[0]
            return {"ok": True, "dimensions": len(vector)}
        answer = await ModelClient(profile).complete(
            [{"role": "user", "content": "只回答 OK"}], max_tokens=32
        )
        if not answer.strip():
            raise RuntimeError("模型连接成功，但没有返回正文")
        tools_supported = True
        tool_error = None
        try:
            decision = await ModelClient(profile).tool_decision(
                [{"role": "user", "content": "调用 echo 工具，参数 text 必须为 OK"}],
                [
                    {
                        "type": "function",
                        "function": {
                            "name": "echo",
                            "description": "回显文本",
                            "parameters": {
                                "type": "object",
                                "properties": {"text": {"type": "string"}},
                                "required": ["text"],
                            },
                        },
                    }
                ],
                thinking_effort="off",
                tool_choice="required",
            )
            tools_supported = bool(decision.get("tool_calls"))
        except Exception as exc:
            tools_supported = False
            tool_error = str(exc)[:500]
        return {
            "ok": True,
            "response": answer,
            "tools_supported": tools_supported,
            "tool_error": tool_error,
        }
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@router.delete("/model-profiles/{profile_id}", status_code=204)
def remove_profile(profile_id: str, session: Session = Depends(get_session)):
    profile = session.get(ModelProfile, profile_id)
    if not profile:
        raise HTTPException(404, "模型配置不存在")
    used = session.scalar(
        select(KnowledgeBase.id).where(KnowledgeBase.embedding_profile_id == profile.id).limit(1)
    )
    used_by_conversation = session.scalar(
        select(Conversation.id).where(Conversation.chat_profile_id == profile.id).limit(1)
    )
    used_by_routing = session.scalar(
        select(KnowledgeBase.id)
        .where(
            (KnowledgeBase.planner_profile_id == profile.id)
            | (KnowledgeBase.local_fallback_profile_id == profile.id)
        )
        .limit(1)
    )
    if profile.is_default or used or used_by_conversation or used_by_routing:
        raise HTTPException(409, "默认或已被知识库使用的模型配置不能删除")
    delete_api_key(profile.api_key_ref)
    session.delete(profile)
    session.commit()


@router.get("/knowledge-bases", response_model=list[KnowledgeBaseRead])
def list_knowledge_bases(session: Session = Depends(get_session)):
    return list(session.scalars(select(KnowledgeBase).order_by(KnowledgeBase.created_at.desc())))


@router.post("/knowledge-bases", response_model=KnowledgeBaseRead, status_code=201)
def create_knowledge_base(body: KnowledgeBaseCreate, session: Session = Depends(get_session)):
    profile = (
        session.get(ModelProfile, body.embedding_profile_id)
        if body.embedding_profile_id
        else _default_profile(session, "embedding")
    )
    if not profile or profile.kind != "embedding":
        raise HTTPException(422, "Embedding 配置无效")
    for profile_id, label in (
        (body.planner_profile_id, "规划模型"),
        (body.local_fallback_profile_id, "本地兜底模型"),
    ):
        selected = session.get(ModelProfile, profile_id) if profile_id else None
        if profile_id and (not selected or selected.kind != "chat"):
            raise HTTPException(422, f"{label}无效")
    if body.local_fallback_profile_id:
        fallback = session.get(ModelProfile, body.local_fallback_profile_id)
        if (fallback.context_window or 0) > 16000:
            raise HTTPException(422, "本地兜底模型上下文不能超过 16000")
    kb = KnowledgeBase(
        name=body.name,
        description=body.description,
        embedding_profile_id=profile.id,
        evidence_threshold=body.evidence_threshold,
        planner_profile_id=body.planner_profile_id,
        local_fallback_profile_id=body.local_fallback_profile_id,
    )
    session.add(kb)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "知识库名称已存在") from exc
    system_folders(session, kb.id)
    session.commit()
    return kb


@router.patch("/knowledge-bases/{kb_id}", response_model=KnowledgeBaseRead)
def update_knowledge_base(
    kb_id: str, body: KnowledgeBaseUpdate, session: Session = Depends(get_session)
):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    changes = body.model_dump(exclude_unset=True)
    for key in ("planner_profile_id", "local_fallback_profile_id"):
        if key in changes and changes[key]:
            profile = session.get(ModelProfile, changes[key])
            if not profile or profile.kind != "chat":
                raise HTTPException(422, f"{key} 对应模型无效")
            if key == "local_fallback_profile_id" and (profile.context_window or 0) > 16000:
                raise HTTPException(422, "本地兜底模型上下文不能超过 16000")
    for key, value in changes.items():
        setattr(kb, key, value)
    session.commit()
    return kb


@router.delete("/knowledge-bases/{kb_id}", status_code=204)
def delete_knowledge_base(kb_id: str, session: Session = Depends(get_session)):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    documents = list(session.scalars(select(Document).where(Document.knowledge_base_id == kb_id)))
    session.execute(delete(IngestionJob).where(IngestionJob.knowledge_base_id == kb_id))
    conversations = list(
        session.scalars(select(Conversation.id).where(Conversation.knowledge_base_id == kb_id))
    )
    if conversations:
        session.execute(delete(Message).where(Message.conversation_id.in_(conversations)))
    session.execute(delete(Conversation).where(Conversation.knowledge_base_id == kb_id))
    datasets = list(
        session.scalars(
            select(EvaluationDataset.id).where(EvaluationDataset.knowledge_base_id == kb_id)
        )
    )
    if datasets:
        case_ids = list(
            session.scalars(
                select(EvaluationCase.id).where(EvaluationCase.dataset_id.in_(datasets))
            )
        )
        run_ids = list(
            session.scalars(select(EvaluationRun.id).where(EvaluationRun.dataset_id.in_(datasets)))
        )
        if case_ids or run_ids:
            session.execute(
                delete(EvaluationResult).where(
                    (EvaluationResult.case_id.in_(case_ids))
                    | (EvaluationResult.run_id.in_(run_ids))
                )
            )
        session.execute(delete(EvaluationCase).where(EvaluationCase.dataset_id.in_(datasets)))
        session.execute(delete(EvaluationRun).where(EvaluationRun.dataset_id.in_(datasets)))
    session.execute(delete(EvaluationDataset).where(EvaluationDataset.knowledge_base_id == kb_id))
    document_ids = [item.id for item in documents]
    task_ids = list(
        session.scalars(select(AgentTask.id).where(AgentTask.knowledge_base_id == kb_id))
    )
    if task_ids:
        session.execute(delete(AgentEvent).where(AgentEvent.task_id.in_(task_ids)))
        session.execute(
            delete(AgentToolExecution).where(AgentToolExecution.task_id.in_(task_ids))
        )
        session.execute(delete(AgentTask).where(AgentTask.id.in_(task_ids)))
    import_session_ids = list(
        session.scalars(
            select(DocumentImportSession.id).where(
                DocumentImportSession.knowledge_base_id == kb_id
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
            delete(DocumentImportSession).where(DocumentImportSession.id.in_(import_session_ids))
        )
    if document_ids:
        session.execute(
            delete(StorageOperation).where(StorageOperation.document_id.in_(document_ids))
        )
        session.execute(
            delete(DocumentVersion).where(DocumentVersion.document_id.in_(document_ids))
        )
        session.execute(
            delete(DocumentTagAssignment).where(
                DocumentTagAssignment.document_id.in_(document_ids)
            )
        )
    session.execute(delete(Document).where(Document.knowledge_base_id == kb_id))
    session.execute(
        delete(StorageOperation).where(StorageOperation.knowledge_base_id == kb_id)
    )
    session.execute(
        delete(DocumentImportSource).where(DocumentImportSource.knowledge_base_id == kb_id)
    )
    session.execute(delete(DocumentTag).where(DocumentTag.knowledge_base_id == kb_id))
    session.execute(delete(DocumentFolder).where(DocumentFolder.knowledge_base_id == kb_id))
    session.delete(kb)
    session.commit()
    try:
        VectorStore(settings.lance_dir).drop_knowledge_base(kb_id)
    except Exception:
        logger.exception("Failed to remove knowledge base vector tables", extra={"kb_id": kb_id})
    for document in documents:
        _delete_document_files(document)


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


@router.delete("/folders/{folder_id}", status_code=204)
def delete_folder(
    folder_id: str,
    mode: str = "folder_only",
    include_shared: bool = False,
    session: Session = Depends(get_session),
):
    folder = session.get(DocumentFolder, folder_id)
    if not folder:
        raise HTTPException(404, "文件夹不存在")
    if folder.is_system:
        raise HTTPException(409, "系统文件夹不能删除")
    del mode, include_shared
    try:
        trash_folders(session, [folder])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()


@router.post("/documents/folders/bulk")
def update_document_folders(body: FolderMembershipBulk, session: Session = Depends(get_session)):
    documents = list(session.scalars(select(Document).where(Document.id.in_(body.document_ids))))
    if len(documents) != len(set(body.document_ids)):
        raise HTTPException(404, "部分资料不存在")
    kb_ids = {item.knowledge_base_id for item in documents}
    if len(kb_ids) != 1:
        raise HTTPException(422, "不能跨知识库批量归类")
    kb_id = next(iter(kb_ids))
    all_folder_ids = list(dict.fromkeys(body.add_folder_ids + body.remove_folder_ids))
    try:
        descendant_folder_ids(session, kb_id, all_folder_ids)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if body.add_folder_ids:
        set_primary_folder(session, documents, body.add_folder_ids[0])
    elif body.remove_folder_ids:
        unfiled = system_folders(session, kb_id)["unfiled"]
        targets = [
            document
            for document in documents
            if document.primary_folder_id in body.remove_folder_ids
        ]
        set_primary_folder(session, targets, unfiled.id)
    session.commit()
    return {"updated": len(documents)}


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
                descendant_folder_ids(session, kb_id, [folder_id])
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
    add_memberships(session, [document.id], folder_ids)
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


def _safe_relative_path(value: str | None) -> PurePosixPath:
    raw = (value or "").replace("\\", "/")
    if not raw:
        return PurePosixPath()
    path = PurePosixPath(raw)
    if (
        path.is_absolute()
        or re.match(r"^[A-Za-z]:/", raw)
        or any(part in {"", ".", ".."} for part in raw.split("/"))
    ):
        raise HTTPException(422, "目录路径无效")
    return path


def _upload_target_folder(
    session: Session,
    kb_id: str,
    folder_id: str | None,
    relative_path: str | None,
) -> DocumentFolder:
    base = (
        session.get(DocumentFolder, folder_id)
        if folder_id
        else system_folders(session, kb_id)["unfiled"]
    )
    if not base or base.knowledge_base_id != kb_id:
        raise HTTPException(422, "目标文件夹不属于当前知识库")
    path = _safe_relative_path(relative_path)
    current = base
    parts = path.parts[:-1]
    if parts and parts[0] == base.name:
        parts = parts[1:]
    for part in parts:
        if not part or part in {".", ".."}:
            continue
        child = session.scalar(
            select(DocumentFolder).where(
                DocumentFolder.knowledge_base_id == kb_id,
                DocumentFolder.parent_id == current.id,
                DocumentFolder.name == part,
            )
        )
        if not child:
            child = DocumentFolder(knowledge_base_id=kb_id, parent_id=current.id, name=part)
            session.add(child)
            session.flush()
        current = child
    return current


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
    if relative_paths and len(relative_paths) != len(files):
        raise HTTPException(422, "文件与相对路径数量不一致")
    if conflict_mode not in {"ask", "replace", "copy"}:
        raise HTTPException(422, "同名处理方式无效")
    for relative_path in relative_paths:
        _safe_relative_path(relative_path)
    if conflict_mode == "ask":
        for index, upload in enumerate(files):
            relative_path = relative_paths[index] if relative_paths else upload.filename
            file_name = PurePosixPath(
                (relative_path or upload.filename or "file").replace("\\", "/")
            ).name
            if not is_supported_document(Path(file_name)):
                continue
            target = _upload_target_folder(session, kb_id, folder_id, relative_path)
            conflict = session.scalar(
                select(Document.id).where(
                    Document.knowledge_base_id == kb_id,
                    Document.primary_folder_id == target.id,
                    Document.name == file_name,
                    Document.deleted_at.is_(None),
                )
            )
            if conflict:
                session.rollback()
                raise HTTPException(409, f"当前文件夹已存在同名资料：{file_name}")
    jobs = []
    skipped: list[str] = []
    for index, upload in enumerate(files):
        relative_path = relative_paths[index] if relative_paths else upload.filename
        file_name = PurePosixPath((relative_path or upload.filename or "file").replace("\\", "/")).name
        if not is_supported_document(Path(file_name)):
            skipped.append(file_name)
            await upload.close()
            continue
        path, sha256, _size = await _persist_upload(kb_id, upload)
        target = _upload_target_folder(session, kb_id, folder_id, relative_path)
        existing = session.scalar(
            select(Document).where(
                Document.knowledge_base_id == kb_id,
                Document.primary_folder_id == target.id,
                Document.name == file_name,
                Document.deleted_at.is_(None),
            )
        )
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
            while session.scalar(
                select(Document.id).where(
                    Document.knowledge_base_id == kb_id,
                    Document.primary_folder_id == target.id,
                    Document.name == file_name,
                    Document.deleted_at.is_(None),
                )
            ):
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


def _delete_document_files(document: Document) -> None:
    path = Path(document.stored_path)
    if path.parent.exists():
        shutil.rmtree(path.parent, ignore_errors=True)
    if document.parsed_path:
        try:
            Path(document.parsed_path).unlink(missing_ok=True)
        except OSError:
            logger.exception(
                "Failed to remove parsed document artifact",
                extra={"document_id": document.id},
            )


@router.post("/documents/bulk-delete", status_code=204)
def delete_documents(body: DocumentBulk, session: Session = Depends(get_session)):
    document_ids = list(dict.fromkeys(body.document_ids))
    documents = list(session.scalars(select(Document).where(Document.id.in_(document_ids))))
    if len(documents) != len(document_ids):
        raise HTTPException(404, "部分文档不存在")
    if len({document.knowledge_base_id for document in documents}) != 1:
        raise HTTPException(422, "不能跨知识库批量删除")
    trash_documents(session, documents)
    session.commit()
    return Response(status_code=204)


@router.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: str, session: Session = Depends(get_session)):
    document = session.get(Document, document_id)
    if not document:
        raise HTTPException(404, "文档不存在")
    trash_documents(session, [document])
    session.commit()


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


@router.get("/jobs", response_model=list[JobRead])
def list_jobs(knowledge_base_id: str | None = None, session: Session = Depends(get_session)):
    query = select(IngestionJob)
    if knowledge_base_id:
        query = query.where(IngestionJob.knowledge_base_id == knowledge_base_id)
    return list(session.scalars(query.order_by(IngestionJob.created_at.desc()).limit(500)))


@router.post("/knowledge-bases/{kb_id}/jobs/retry-failed")
def retry_failed_jobs(kb_id: str, session: Session = Depends(get_session)):
    if not session.get(KnowledgeBase, kb_id):
        raise HTTPException(404, "知识库不存在")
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
    if not session.get(KnowledgeBase, kb_id):
        raise HTTPException(404, "知识库不存在")
    await asyncio.to_thread(VectorStore(settings.lance_dir).optimize, kb_id)
    return {"ok": True}


@router.post("/retrieval/debug", response_model=RetrievalTrace)
async def retrieval_debug(body: RetrievalDebugRequest, session: Session = Depends(get_session)):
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


@router.post("/conversations", response_model=ConversationRead, status_code=201)
def create_conversation(body: ConversationCreate, session: Session = Depends(get_session)):
    if not session.get(KnowledgeBase, body.knowledge_base_id):
        raise HTTPException(404, "知识库不存在")
    profile = (
        session.get(ModelProfile, body.chat_profile_id)
        if body.chat_profile_id
        else _default_profile(session, "chat")
    )
    if not profile or profile.kind != "chat":
        raise HTTPException(422, "对话模型配置无效")
    conversation = Conversation(**body.model_dump(exclude={"chat_profile_id"}))
    conversation.chat_profile_id = profile.id
    session.add(conversation)
    session.commit()
    return conversation


@router.get("/conversations", response_model=list[ConversationRead])
def list_conversations(
    knowledge_base_id: str | None = None, session: Session = Depends(get_session)
):
    query = select(Conversation)
    if knowledge_base_id:
        query = query.where(Conversation.knowledge_base_id == knowledge_base_id)
    return list(session.scalars(query.order_by(Conversation.updated_at.desc())))


@router.patch("/conversations/{conversation_id}", response_model=ConversationRead)
def update_conversation(
    conversation_id: str,
    body: ConversationUpdate,
    session: Session = Depends(get_session),
):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    changes = body.model_dump(exclude_unset=True)
    if "chat_profile_id" in changes:
        profile = session.get(ModelProfile, changes["chat_profile_id"])
        if not profile or profile.kind != "chat":
            raise HTTPException(422, "对话模型配置无效")
    for key, value in changes.items():
        setattr(conversation, key, value)
    conversation.updated_at = utcnow()
    session.commit()
    return conversation


@router.post(
    "/conversations/{conversation_id}/retrieval-scope/reset", response_model=ConversationRead
)
def reset_conversation_retrieval_scope(
    conversation_id: str, session: Session = Depends(get_session)
):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    conversation.active_retrieval_folder_ids_json = "[]"
    conversation.updated_at = utcnow()
    session.commit()
    return conversation


@router.delete("/conversations/{conversation_id}/messages", status_code=204)
def clear_conversation(conversation_id: str, session: Session = Depends(get_session)):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    _delete_conversation_jobs(session, conversation_id)
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    conversation.active_retrieval_folder_ids_json = "[]"
    conversation.updated_at = utcnow()
    session.commit()


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str, session: Session = Depends(get_session)):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    _delete_conversation_jobs(session, conversation_id)
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    session.delete(conversation)
    session.commit()


def _delete_conversation_jobs(session: Session, conversation_id: str) -> None:
    for job in session.scalars(
        select(IngestionJob).where(IngestionJob.job_type == "chat")
    ):
        if json.loads(job.payload_json).get("conversation_id") != conversation_id:
            continue
        if job.status == "running":
            job.status = "canceled"
            job.payload_json = json.dumps(
                {"conversation_id": conversation_id, "cleared": True}
            )
            job.finished_at = utcnow()
        else:
            session.delete(job)


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageRead])
def list_messages(conversation_id: str, session: Session = Depends(get_session)):
    if not session.get(Conversation, conversation_id):
        raise HTTPException(404, "对话不存在")
    messages = list(
        session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at)
        )
    )
    return [
        MessageRead(
            id=item.id,
            role=item.role,
            content=item.content,
            citations=json.loads(item.citations_json),
            model_label=item.model_label,
            status=item.status,
            error=item.error,
            retrieval_folder_ids=json.loads(item.retrieval_folder_ids_json or "[]"),
            scope_source=item.scope_source,
            failure_stage=item.failure_stage,
            locally_retryable=item.locally_retryable,
            created_at=item.created_at,
        )
        for item in messages
    ]


def _sse(event: str, payload: object) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


def _requests_full_scope(content: str) -> bool:
    value = re.sub(r"\s+", "", content)
    return "@全部资料" in value or any(
        marker in value
        for marker in (
            "从全部资料中",
            "基于全部资料",
            "检索全部资料",
            "在整个知识库中",
            "不要限制文件夹",
        )
    )


@router.post("/conversations/{conversation_id}/messages/stream")
def stream_message(conversation_id: str, body: ChatRequest):
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        if not conversation:
            raise HTTPException(404, "对话不存在")
        active_jobs = session.scalars(
            select(IngestionJob).where(
                IngestionJob.job_type == "chat",
                IngestionJob.status.in_({"queued", "running"}),
            )
        )
        if any(
            json.loads(item.payload_json).get("conversation_id") == conversation_id
            for item in active_jobs
        ):
            raise HTTPException(409, "当前会话已有回答正在后台生成")
        if body.chat_profile_id:
            requested_profile = session.get(ModelProfile, body.chat_profile_id)
            if not requested_profile or requested_profile.kind != "chat":
                raise HTTPException(422, "对话模型配置无效")
            conversation.chat_profile_id = requested_profile.id
        if body.thinking_enabled is not None:
            conversation.thinking_enabled = body.thinking_enabled
        if body.thinking_effort is not None:
            conversation.thinking_effort = body.thinking_effort
        if body.scope_action == "reset" or _requests_full_scope(body.content):
            effective_folder_ids: list[str] = []
            scope_source = "reset"
            conversation.active_retrieval_folder_ids_json = "[]"
        elif body.scope_action == "set" or body.retrieval_folder_ids:
            try:
                descendant_folder_ids(
                    session, conversation.knowledge_base_id, body.retrieval_folder_ids
                )
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            effective_folder_ids = list(dict.fromkeys(body.retrieval_folder_ids))
            scope_source = "mention"
            conversation.active_retrieval_folder_ids_json = json.dumps(effective_folder_ids)
        else:
            effective_folder_ids = json.loads(conversation.active_retrieval_folder_ids_json or "[]")
            scope_source = "inherited" if effective_folder_ids else "default"
        message_profile = session.get(ModelProfile, conversation.chat_profile_id)
        user_message = Message(
            conversation_id=conversation_id,
            role="user",
            content=body.content,
            status="succeeded",
            retrieval_folder_ids_json=json.dumps(effective_folder_ids),
            scope_source=scope_source,
        )
        assistant = Message(
            conversation_id=conversation_id,
            role="assistant",
            content="",
            model_label=(
                f"{message_profile.name} · {message_profile.model}" if message_profile else ""
            ),
            status="queued",
        )
        session.add_all([user_message, assistant])
        session.flush()
        job = IngestionJob(
            knowledge_base_id=conversation.knowledge_base_id,
            job_type="chat",
            payload_json=json.dumps(
                {
                    "conversation_id": conversation.id,
                    "user_message_id": user_message.id,
                    "assistant_message_id": assistant.id,
                },
                ensure_ascii=False,
            ),
        )
        session.add(job)
        if conversation.title in {"新对话", "知识库问答"}:
            conversation.title = re.sub(r"\s+", " ", body.content).strip()[:32]
        conversation.updated_at = utcnow()
        session.commit()
        job_id = job.id
        assistant_id = assistant.id

    async def generate():
        retrieval_sent = False
        yield _sse("accepted", {"message_id": assistant_id, "job_id": job_id})
        while True:
            with SessionLocal() as session:
                job = session.get(IngestionJob, job_id)
                assistant = session.get(Message, assistant_id)
                if not job or not assistant:
                    yield _sse("error", {"message": "后台回答任务已取消"})
                    return
                payload = json.loads(job.payload_json)
                retrieval = payload.get("retrieval")
                if retrieval and not retrieval_sent:
                    retrieval_sent = True
                    yield _sse("retrieval", retrieval)
                if assistant.status == "succeeded":
                    yield _sse("token", {"content": assistant.content, "replace": True})
                    yield _sse("citations", json.loads(assistant.citations_json))
                    yield _sse("done", {"message_id": assistant.id})
                    return
                if assistant.status == "failed" or job.status == "failed":
                    yield _sse(
                        "error",
                        {
                            "message": assistant.error or job.error or "回答生成失败",
                            "message_id": assistant.id,
                            "locally_retryable": assistant.locally_retryable,
                        },
                    )
                    return
                if job.status == "canceled":
                    yield _sse("error", {"message": "后台回答任务已取消"})
                    return
            await asyncio.sleep(0.5)

    return StreamingResponse(generate(), media_type="text/event-stream")


@router.post("/messages/{message_id}/retry-local", status_code=202)
def retry_message_locally(message_id: str, session: Session = Depends(get_session)):
    failed = session.get(Message, message_id)
    if not failed or failed.role != "assistant" or not failed.locally_retryable:
        raise HTTPException(409, "该回答不能使用本地模型重试")
    conversation = session.get(Conversation, failed.conversation_id)
    kb = session.get(KnowledgeBase, conversation.knowledge_base_id) if conversation else None
    profile = session.get(ModelProfile, kb.local_fallback_profile_id) if kb else None
    if not profile or profile.kind != "chat" or (profile.context_window or 0) > 16000:
        raise HTTPException(409, "知识库尚未配置 12K 本地兜底模型")
    messages = list(
        session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.created_at)
        )
    )
    failed_index = next(index for index, item in enumerate(messages) if item.id == failed.id)
    user_message = next(
        (item for item in reversed(messages[:failed_index]) if item.role == "user"), None
    )
    if not user_message:
        raise HTTPException(409, "找不到对应的用户问题")
    failed_payload: dict = {}
    for candidate in session.scalars(select(IngestionJob).where(IngestionJob.job_type == "chat")):
        payload = json.loads(candidate.payload_json or "{}")
        if payload.get("assistant_message_id") == failed.id:
            failed_payload = payload
            break
    assistant = Message(
        conversation_id=conversation.id,
        role="assistant",
        content="",
        model_label=f"{profile.name} · {profile.model}",
        status="queued",
        retrieval_folder_ids_json=user_message.retrieval_folder_ids_json,
        scope_source=user_message.scope_source,
    )
    session.add(assistant)
    session.flush()
    job = IngestionJob(
        knowledge_base_id=conversation.knowledge_base_id,
        job_type="chat",
        payload_json=json.dumps(
            {
                "conversation_id": conversation.id,
                "user_message_id": user_message.id,
                "assistant_message_id": assistant.id,
                "profile_id_override": profile.id,
                "retry_of": failed.id,
                **(
                    {"retrieval_override": failed_payload["retrieval"]}
                    if failed_payload.get("retrieval")
                    else {"local_replan": True}
                ),
            },
            ensure_ascii=False,
        ),
    )
    session.add(job)
    session.commit()
    return {"message_id": assistant.id, "job_id": job.id}


@router.get("/evaluations/datasets", response_model=list[EvaluationDatasetRead])
def list_evaluation_datasets(
    knowledge_base_id: str | None = None, session: Session = Depends(get_session)
):
    query = select(EvaluationDataset)
    if knowledge_base_id:
        query = query.where(EvaluationDataset.knowledge_base_id == knowledge_base_id)
    return list(session.scalars(query.order_by(EvaluationDataset.created_at.desc())))


@router.post("/evaluations/datasets", response_model=EvaluationDatasetRead, status_code=201)
def create_evaluation_dataset(
    body: EvaluationDatasetCreate, session: Session = Depends(get_session)
):
    if not session.get(KnowledgeBase, body.knowledge_base_id):
        raise HTTPException(404, "知识库不存在")
    dataset = EvaluationDataset(**body.model_dump())
    session.add(dataset)
    session.commit()
    return dataset


@router.post("/evaluations/datasets/{dataset_id}/cases", status_code=201)
def add_evaluation_case(
    dataset_id: str, body: EvaluationCaseCreate, session: Session = Depends(get_session)
):
    if not session.get(EvaluationDataset, dataset_id):
        raise HTTPException(404, "评测集不存在")
    case = EvaluationCase(
        dataset_id=dataset_id,
        question=body.question,
        reference_answer=body.reference_answer,
        answerable=body.answerable,
        expected_document_ids_json=json.dumps(body.expected_document_ids),
        expected_evidence_texts_json=json.dumps(body.expected_evidence_texts, ensure_ascii=False),
        retrieval_folder_ids_json=json.dumps(body.retrieval_folder_ids),
        tags_json=json.dumps(body.tags, ensure_ascii=False),
        notes=body.notes,
        status=body.status,
    )
    session.add(case)
    session.commit()
    return {"id": case.id}


def _evaluation_case_payload(case: EvaluationCase) -> dict:
    return {
        "id": case.id,
        "question": case.question,
        "reference_answer": case.reference_answer,
        "answerable": case.answerable,
        "expected_document_ids": json.loads(case.expected_document_ids_json or "[]"),
        "expected_evidence_texts": json.loads(case.expected_evidence_texts_json or "[]"),
        "retrieval_folder_ids": json.loads(case.retrieval_folder_ids_json or "[]"),
        "tags": json.loads(case.tags_json or "[]"),
        "notes": case.notes,
        "status": case.status,
    }


@router.get("/evaluations/datasets/{dataset_id}/cases")
def list_evaluation_cases(dataset_id: str, session: Session = Depends(get_session)):
    return [
        _evaluation_case_payload(case)
        for case in session.scalars(
            select(EvaluationCase)
            .where(EvaluationCase.dataset_id == dataset_id)
            .order_by(EvaluationCase.created_at)
        )
    ]


@router.patch("/evaluations/cases/{case_id}")
def update_evaluation_case(
    case_id: str, body: EvaluationCaseUpdate, session: Session = Depends(get_session)
):
    case = session.get(EvaluationCase, case_id)
    if not case:
        raise HTTPException(404, "评测用例不存在")
    values = body.model_dump(exclude_unset=True)
    json_fields = {
        "expected_document_ids": "expected_document_ids_json",
        "expected_evidence_texts": "expected_evidence_texts_json",
        "retrieval_folder_ids": "retrieval_folder_ids_json",
        "tags": "tags_json",
    }
    for key, value in values.items():
        if key in json_fields:
            setattr(case, json_fields[key], json.dumps(value, ensure_ascii=False))
        else:
            setattr(case, key, value)
    session.commit()
    return _evaluation_case_payload(case)


@router.get("/evaluations/datasets/{dataset_id}/cases/export")
def export_evaluation_cases(
    dataset_id: str,
    format: str = "json",
    session: Session = Depends(get_session),
):
    dataset = session.get(EvaluationDataset, dataset_id)
    if not dataset:
        raise HTTPException(404, "评测集不存在")
    cases = [
        _evaluation_case_payload(case)
        for case in session.scalars(
            select(EvaluationCase)
            .where(EvaluationCase.dataset_id == dataset_id)
            .order_by(EvaluationCase.created_at)
        )
    ]
    if format == "json":
        return Response(
            json.dumps(cases, ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="evaluation-{dataset_id}.json"'},
        )
    if format != "csv":
        raise HTTPException(422, "导出格式只支持 json 或 csv")
    output = io.StringIO()
    fields = [
        "question",
        "reference_answer",
        "answerable",
        "expected_document_ids",
        "expected_evidence_texts",
        "retrieval_folder_ids",
        "tags",
        "notes",
        "status",
    ]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for case in cases:
        writer.writerow(
            {
                key: json.dumps(case[key], ensure_ascii=False)
                if isinstance(case[key], list)
                else case[key]
                for key in fields
            }
        )
    return Response(
        "\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="evaluation-{dataset_id}.csv"'},
    )


@router.post("/evaluations/datasets/{dataset_id}/cases/import")
async def import_evaluation_cases(
    dataset_id: str,
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
):
    if not session.get(EvaluationDataset, dataset_id):
        raise HTTPException(404, "评测集不存在")
    content = await file.read(5 * 1024 * 1024 + 1)
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(413, "评测用例文件不能超过 5 MB")
    try:
        text_content = content.decode("utf-8-sig")
        if (file.filename or "").lower().endswith(".csv"):
            rows = list(csv.DictReader(io.StringIO(text_content)))
            payloads = []
            for row in rows:
                payloads.append(
                    {
                        **row,
                        "answerable": str(row.get("answerable", "true")).lower()
                        in {"true", "1", "yes"},
                        **{
                            key: json.loads(row.get(key) or "[]")
                            for key in (
                                "expected_document_ids",
                                "expected_evidence_texts",
                                "retrieval_folder_ids",
                                "tags",
                            )
                        },
                    }
                )
        else:
            payloads = json.loads(text_content)
        values = [EvaluationCaseCreate.model_validate(item) for item in payloads]
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(422, f"评测用例文件无效：{exc}") from exc
    for body in values:
        session.add(
            EvaluationCase(
                dataset_id=dataset_id,
                question=body.question,
                reference_answer=body.reference_answer,
                answerable=body.answerable,
                expected_document_ids_json=json.dumps(body.expected_document_ids),
                expected_evidence_texts_json=json.dumps(
                    body.expected_evidence_texts, ensure_ascii=False
                ),
                retrieval_folder_ids_json=json.dumps(body.retrieval_folder_ids),
                tags_json=json.dumps(body.tags, ensure_ascii=False),
                notes=body.notes,
                status=body.status,
            )
        )
    session.commit()
    return {"imported": len(values)}


@router.post("/evaluations/datasets/{dataset_id}/cases/from-message/{message_id}")
def evaluation_case_from_message(
    dataset_id: str,
    message_id: str,
    session: Session = Depends(get_session),
):
    dataset = session.get(EvaluationDataset, dataset_id)
    message = session.get(Message, message_id)
    if not dataset or not message or message.role != "user":
        raise HTTPException(404, "评测集或用户消息不存在")
    conversation = session.get(Conversation, message.conversation_id)
    if not conversation or conversation.knowledge_base_id != dataset.knowledge_base_id:
        raise HTTPException(422, "消息不属于评测集的知识库")
    answer = session.scalar(
        select(Message)
        .where(
            Message.conversation_id == message.conversation_id,
            Message.role == "assistant",
            Message.created_at >= message.created_at,
        )
        .order_by(Message.created_at)
    )
    citations = json.loads(answer.citations_json or "[]") if answer else []
    case = EvaluationCase(
        dataset_id=dataset_id,
        question=message.content,
        reference_answer=answer.content if answer and answer.status == "succeeded" else "",
        expected_document_ids_json=json.dumps(
            list(dict.fromkeys(item["document_id"] for item in citations))
        ),
        retrieval_folder_ids_json=message.retrieval_folder_ids_json or "[]",
        notes="从聊天加入，需人工审核",
        status="draft",
    )
    session.add(case)
    session.commit()
    return {"id": case.id, "status": case.status}


@router.post(
    "/evaluations/datasets/{dataset_id}/runs", response_model=EvaluationRunRead, status_code=202
)
def start_evaluation(
    dataset_id: str,
    body: EvaluationRunCreate,
    session: Session = Depends(get_session),
):
    dataset = session.get(EvaluationDataset, dataset_id)
    if not dataset:
        raise HTTPException(404, "评测集不存在")
    kb = session.get(KnowledgeBase, dataset.knowledge_base_id)
    answer = session.get(ModelProfile, body.answer_profile_id)
    judge = session.get(ModelProfile, body.judge_profile_id)
    planner = (
        session.get(ModelProfile, body.planner_profile_id) if body.planner_profile_id else None
    )
    if not answer or answer.kind != "chat" or not judge or judge.kind != "chat":
        raise HTTPException(422, "被测模型或裁判模型无效")
    if body.planner_profile_id and (not planner or planner.kind != "chat"):
        raise HTTPException(422, "规划模型无效")
    embedding = session.get(ModelProfile, kb.embedding_profile_id) if kb else None
    run = EvaluationRun(
        dataset_id=dataset_id,
        config_json=json.dumps(
            {
                "answer_profile_id": answer.id,
                "judge_profile_id": judge.id,
                "planner_profile_id": planner.id if planner else None,
                "context_budget_policy": body.context_budget_policy,
                "chat_model": answer.model,
                "embedding_model": embedding.model if embedding else None,
                "evidence_threshold": kb.evidence_threshold if kb else None,
                "retrieval": {"vector_top_k": 30, "fts_top_k": 30, "rerank_top_k": 30},
            }
        ),
    )
    session.add(run)
    session.flush()
    session.add(
        IngestionJob(
            knowledge_base_id=dataset.knowledge_base_id,
            job_type="evaluate",
            payload_json=json.dumps({"run_id": run.id}),
        )
    )
    session.commit()
    return run


@router.get("/evaluations/runs", response_model=list[EvaluationRunRead])
def list_evaluation_runs(dataset_id: str | None = None, session: Session = Depends(get_session)):
    query = select(EvaluationRun)
    if dataset_id:
        query = query.where(EvaluationRun.dataset_id == dataset_id)
    return list(session.scalars(query.order_by(EvaluationRun.created_at.desc()).limit(100)))


@router.get("/evaluations/runs/{run_id}/results")
def list_evaluation_results(run_id: str, session: Session = Depends(get_session)):
    if not session.get(EvaluationRun, run_id):
        raise HTTPException(404, "评测运行不存在")
    return [
        {
            "id": item.id,
            "case_id": item.case_id,
            "answer": item.answer,
            "trace": json.loads(item.trace_json),
            "citations": json.loads(item.citations_json),
            "metrics": json.loads(item.metrics_json),
            "latency": json.loads(item.latency_json),
            "token_usage": json.loads(item.token_usage_json),
            "human_score": item.human_score,
            "human_notes": item.human_notes,
        }
        for item in session.scalars(
            select(EvaluationResult)
            .where(EvaluationResult.run_id == run_id)
            .order_by(EvaluationResult.created_at)
        )
    ]


@router.patch("/evaluations/results/{result_id}")
def review_evaluation_result(
    result_id: str, body: EvaluationResultReview, session: Session = Depends(get_session)
):
    result = session.get(EvaluationResult, result_id)
    if not result:
        raise HTTPException(404, "评测结果不存在")
    result.human_score = body.human_score
    result.human_notes = body.human_notes
    session.commit()
    return {"id": result.id, **body.model_dump()}
