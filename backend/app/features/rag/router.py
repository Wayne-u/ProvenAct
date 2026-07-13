from __future__ import annotations

import asyncio
import hashlib
import ipaddress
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
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...config import get_settings
from ...database import get_session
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
)
from ..agent.models import AgentEvent, AgentResearchSubtask, AgentTask, AgentToolExecution
from ..chat.service import delete_conversation_runs
from .retrieval import retrieve
from ...schemas import (
    DocumentRead,
    DocumentListRead,
    FolderCreate,
    FolderRead,
    FolderUpdate,
    HealthRead,
    JobRead,
    KnowledgeBaseCreate,
    KnowledgeBaseRead,
    KnowledgeBaseUpdate,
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
from .folders import descendant_folder_ids, system_folders
from .evaluation_routes import router as evaluation_router
from .conversation_routes import router as conversation_router
from ..files.service import (
    create_version_job,
    default_folder,
    ensure_relative_folder,
    safe_relative_path,
)

logger = logging.getLogger(__name__)


settings = get_settings()
router = APIRouter()
router.include_router(evaluation_router)
router.include_router(conversation_router)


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
    planner = (
        session.get(ModelProfile, body.planner_profile_id)
        if body.planner_profile_id
        else session.scalar(
            select(ModelProfile)
            .where(
                ModelProfile.kind == "chat",
                ~func.lower(ModelProfile.base_url).contains("localhost"),
                ~func.lower(ModelProfile.base_url).contains("127.0.0.1"),
            )
            .order_by(ModelProfile.is_default.desc())
            .limit(1)
        )
    )
    for profile_id, label in (
        (body.local_fallback_profile_id, "本地兜底模型"),
    ):
        selected = session.get(ModelProfile, profile_id) if profile_id else None
        if profile_id and (not selected or selected.kind != "chat"):
            raise HTTPException(422, f"{label}无效")
    if body.planner_profile_id and (not planner or planner.kind != "chat"):
        raise HTTPException(422, "规划模型无效")
    if body.local_fallback_profile_id:
        fallback = session.get(ModelProfile, body.local_fallback_profile_id)
        if (fallback.context_window or 0) > 16000:
            raise HTTPException(422, "本地兜底模型上下文不能超过 16000")
    kb = KnowledgeBase(
        name=body.name,
        description=body.description,
        embedding_profile_id=profile.id,
        evidence_threshold=body.evidence_threshold,
        planner_profile_id=planner.id if planner else None,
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
    task_ids = list(
        session.scalars(select(AgentTask.id).where(AgentTask.knowledge_base_id == kb_id))
    )
    if task_ids:
        session.execute(delete(AgentEvent).where(AgentEvent.task_id.in_(task_ids)))
        session.execute(
            delete(AgentToolExecution).where(AgentToolExecution.task_id.in_(task_ids))
        )
        session.execute(
            delete(AgentResearchSubtask).where(AgentResearchSubtask.task_id.in_(task_ids))
        )
        session.execute(delete(AgentTask).where(AgentTask.id.in_(task_ids)))
    conversations = list(
        session.scalars(select(Conversation.id).where(Conversation.knowledge_base_id == kb_id))
    )
    if conversations:
        delete_conversation_runs(session, conversations)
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
