from __future__ import annotations

import asyncio
import hashlib
import json
import mimetypes
import re
import shutil
from pathlib import Path
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .chat import answer_from_trace, citations_json
from .config import get_settings
from .database import SessionLocal, get_session
from .model_client import ModelClient
from .models import (
    Conversation,
    Document,
    EvaluationCase,
    EvaluationDataset,
    EvaluationRun,
    IngestionJob,
    KnowledgeBase,
    Message,
    ModelProfile,
)
from .retrieval import retrieve
from .schemas import (
    ChatRequest,
    ConversationCreate,
    ConversationRead,
    DocumentRead,
    EvaluationCaseCreate,
    EvaluationDatasetCreate,
    EvaluationDatasetRead,
    EvaluationRunRead,
    HealthRead,
    JobRead,
    KnowledgeBaseCreate,
    KnowledgeBaseRead,
    KnowledgeBaseUpdate,
    MessageRead,
    ModelProfileCreate,
    ModelProfileRead,
    RetrievalDebugRequest,
    RetrievalTrace,
    WebSourceCreate,
    ZoteroSyncRead,
)
from .security import delete_api_key, save_api_key
from .vector_store import VectorStore
from .zotero_sync import ZoteroUnavailable, sync_zotero_library


settings = get_settings()
router = APIRouter()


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
    ollama_ok = False
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            response = await client.get(chat.base_url.rstrip("/") + "/models")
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
    return list(session.scalars(select(ModelProfile).order_by(ModelProfile.kind, ModelProfile.name)))


@router.post("/model-profiles", response_model=ModelProfileRead, status_code=201)
def create_profile(body: ModelProfileCreate, session: Session = Depends(get_session)):
    if body.kind == "embedding" and not body.dimensions:
        raise HTTPException(422, "Embedding 配置必须指定向量维度")
    profile = ModelProfile(**body.model_dump(exclude={"api_key"}))
    session.add(profile)
    session.flush()
    if body.api_key:
        profile.api_key_ref = profile.id
        save_api_key(profile.id, body.api_key)
    if body.is_default:
        session.execute(
            update(ModelProfile)
            .where(ModelProfile.kind == body.kind, ModelProfile.id != profile.id)
            .values(is_default=False)
        )
    session.commit()
    return profile


@router.post("/model-profiles/{profile_id}/default", response_model=ModelProfileRead)
def set_default_profile(profile_id: str, session: Session = Depends(get_session)):
    profile = session.get(ModelProfile, profile_id)
    if not profile:
        raise HTTPException(404, "模型配置不存在")
    session.execute(
        update(ModelProfile)
        .where(ModelProfile.kind == profile.kind)
        .values(is_default=False)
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
            [{"role": "user", "content": "只回答 OK"}], max_tokens=10
        )
        return {"ok": True, "response": answer}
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
    if profile.is_default or used:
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
    kb = KnowledgeBase(
        name=body.name,
        description=body.description,
        embedding_profile_id=profile.id,
        evidence_threshold=body.evidence_threshold,
    )
    session.add(kb)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "知识库名称已存在") from exc
    return kb


@router.patch("/knowledge-bases/{kb_id}", response_model=KnowledgeBaseRead)
def update_knowledge_base(
    kb_id: str, body: KnowledgeBaseUpdate, session: Session = Depends(get_session)
):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    for key, value in body.model_dump(exclude_none=True).items():
        setattr(kb, key, value)
    session.commit()
    return kb


@router.delete("/knowledge-bases/{kb_id}", status_code=204)
def delete_knowledge_base(kb_id: str, session: Session = Depends(get_session)):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    for document in list(
        session.scalars(select(Document).where(Document.knowledge_base_id == kb_id))
    ):
        _delete_document_files(document)
    VectorStore(settings.lance_dir).drop_knowledge_base(kb_id)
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
        session.execute(delete(EvaluationCase).where(EvaluationCase.dataset_id.in_(datasets)))
        session.execute(delete(EvaluationRun).where(EvaluationRun.dataset_id.in_(datasets)))
    session.execute(delete(EvaluationDataset).where(EvaluationDataset.knowledge_base_id == kb_id))
    session.execute(delete(Document).where(Document.knowledge_base_id == kb_id))
    session.delete(kb)
    session.commit()


@router.get("/knowledge-bases/{kb_id}/documents", response_model=list[DocumentRead])
def list_documents(kb_id: str, session: Session = Depends(get_session)):
    return list(
        session.scalars(
            select(Document)
            .where(Document.knowledge_base_id == kb_id)
            .order_by(Document.created_at.desc())
        )
    )


async def _persist_upload(kb_id: str, upload: UploadFile) -> tuple[Path, str, int]:
    safe_name = re.sub(r"[^\w.()\-\u4e00-\u9fff]+", "_", Path(upload.filename or "file").name)
    temporary = settings.upload_dir / kb_id / ("tmp_" + safe_name)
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
) -> tuple[Document, IngestionJob]:
    existing = session.scalar(
        select(Document).where(
            Document.knowledge_base_id == kb.id, Document.sha256 == sha256
        )
    )
    if existing:
        path.unlink(missing_ok=True)
        raise HTTPException(409, f"文档内容已存在：{existing.name}")
    document = Document(
        knowledge_base_id=kb.id,
        name=name,
        source_type=source_type,
        source_uri=source_uri,
        stored_path="",
        sha256=sha256,
        mime_type=mime_type,
    )
    session.add(document)
    session.flush()
    final_dir = settings.upload_dir / kb.id / document.id
    final_dir.mkdir(parents=True, exist_ok=True)
    final_path = final_dir / path.name.removeprefix("tmp_")
    shutil.move(path, final_path)
    document.stored_path = str(final_path)
    job = IngestionJob(knowledge_base_id=kb.id, document_id=document.id)
    session.add(job)
    session.commit()
    return document, job


@router.post("/knowledge-bases/{kb_id}/documents", response_model=list[JobRead], status_code=202)
async def upload_documents(
    kb_id: str,
    files: list[UploadFile] = File(...),
    session: Session = Depends(get_session),
):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    jobs = []
    for upload in files:
        path, sha256, _size = await _persist_upload(kb_id, upload)
        _document, job = _create_document_job(
            session,
            kb,
            upload.filename or path.name,
            "file",
            None,
            path,
            sha256,
            upload.content_type or mimetypes.guess_type(path.name)[0],
        )
        jobs.append(job)
    return jobs


@router.post("/knowledge-bases/{kb_id}/sources/web", response_model=JobRead, status_code=202)
async def import_web_source(
    kb_id: str, body: WebSourceCreate, session: Session = Depends(get_session)
):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    parsed = urlparse(body.url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(422, "只支持有效的 HTTP/HTTPS URL")
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        response = await client.get(body.url, headers={"User-Agent": "LocalRAG/0.1"})
        response.raise_for_status()
        content = response.content
    if len(content) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, "网页内容过大")
    soup = BeautifulSoup(content, "html.parser")
    title = soup.title.string.strip() if soup.title and soup.title.string else parsed.netloc
    safe = re.sub(r"[^\w\-\u4e00-\u9fff]+", "_", title)[:100] + ".html"
    temp = settings.upload_dir / kb_id / ("tmp_" + safe)
    temp.parent.mkdir(parents=True, exist_ok=True)
    temp.write_bytes(content)
    _document, job = _create_document_job(
        session,
        kb,
        title,
        "web",
        str(response.url),
        temp,
        hashlib.sha256(content).hexdigest(),
        response.headers.get("content-type", "text/html").split(";")[0],
    )
    return job


@router.post(
    "/knowledge-bases/{kb_id}/sources/zotero",
    response_model=ZoteroSyncRead,
    status_code=202,
)
async def import_zotero_library(kb_id: str, session: Session = Depends(get_session)):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    try:
        return await sync_zotero_library(session, kb)
    except ZoteroUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


def _delete_document_files(document: Document) -> None:
    path = Path(document.stored_path)
    if path.parent.exists():
        shutil.rmtree(path.parent)
    if document.parsed_path:
        Path(document.parsed_path).unlink(missing_ok=True)


@router.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: str, session: Session = Depends(get_session)):
    document = session.get(Document, document_id)
    if not document:
        raise HTTPException(404, "文档不存在")
    VectorStore(settings.lance_dir).delete_document(document.knowledge_base_id, document.id)
    _delete_document_files(document)
    session.execute(delete(IngestionJob).where(IngestionJob.document_id == document.id))
    session.delete(document)
    session.commit()


@router.get("/documents/{document_id}/source")
def document_source(document_id: str, session: Session = Depends(get_session)):
    document = session.get(Document, document_id)
    if not document:
        raise HTTPException(404, "文档不存在")
    return FileResponse(document.stored_path, filename=document.name)


@router.get("/jobs", response_model=list[JobRead])
def list_jobs(knowledge_base_id: str | None = None, session: Session = Depends(get_session)):
    query = select(IngestionJob)
    if knowledge_base_id:
        query = query.where(IngestionJob.knowledge_base_id == knowledge_base_id)
    return list(session.scalars(query.order_by(IngestionJob.created_at.desc()).limit(100)))


@router.post("/jobs/{job_id}/cancel", response_model=JobRead)
def cancel_job(job_id: str, session: Session = Depends(get_session)):
    job = session.get(IngestionJob, job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    if job.status != "queued":
        raise HTTPException(409, "只能取消尚未开始的任务")
    job.status = "canceled"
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
    return await retrieve(session, body.knowledge_base_id, body.query)


@router.post("/conversations", response_model=ConversationRead, status_code=201)
def create_conversation(body: ConversationCreate, session: Session = Depends(get_session)):
    if not session.get(KnowledgeBase, body.knowledge_base_id):
        raise HTTPException(404, "知识库不存在")
    conversation = Conversation(**body.model_dump())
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
            created_at=item.created_at,
        )
        for item in messages
    ]


def _sse(event: str, payload: object) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


@router.post("/conversations/{conversation_id}/messages/stream")
def stream_message(conversation_id: str, body: ChatRequest):
    async def generate():
        with SessionLocal() as session:
            conversation = session.get(Conversation, conversation_id)
            if not conversation:
                yield _sse("error", {"message": "对话不存在"})
                return
            previous = list(
                session.scalars(
                    select(Message)
                    .where(Message.conversation_id == conversation_id)
                    .order_by(Message.created_at.desc())
                    .limit(6)
                )
            )
            history = [
                {"role": item.role, "content": item.content} for item in reversed(previous)
            ]
            user_message = Message(
                conversation_id=conversation_id, role="user", content=body.content
            )
            session.add(user_message)
            session.commit()
            try:
                trace = await retrieve(
                    session, conversation.knowledge_base_id, body.content, history
                )
                yield _sse("retrieval", trace.model_dump())
                answer, citations = await answer_from_trace(
                    session, conversation.knowledge_base_id, body.content, trace
                )
                for start in range(0, len(answer), 24):
                    yield _sse("token", {"content": answer[start : start + 24]})
                    await asyncio.sleep(0)
                assistant = Message(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=answer,
                    citations_json=citations_json(citations),
                )
                session.add(assistant)
                session.commit()
                yield _sse("citations", [item.model_dump() for item in citations])
                yield _sse("done", {"message_id": assistant.id})
            except Exception as exc:
                yield _sse("error", {"message": str(exc)})

    return StreamingResponse(generate(), media_type="text/event-stream")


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
        relevant_document_ids_json=json.dumps(body.relevant_document_ids),
        relevant_chunk_ids_json=json.dumps(body.relevant_chunk_ids),
    )
    session.add(case)
    session.commit()
    return {"id": case.id}


@router.get("/evaluations/datasets/{dataset_id}/cases")
def list_evaluation_cases(dataset_id: str, session: Session = Depends(get_session)):
    return [
        {
            "id": case.id,
            "question": case.question,
            "reference_answer": case.reference_answer,
            "relevant_document_ids": json.loads(case.relevant_document_ids_json),
            "relevant_chunk_ids": json.loads(case.relevant_chunk_ids_json),
        }
        for case in session.scalars(
            select(EvaluationCase)
            .where(EvaluationCase.dataset_id == dataset_id)
            .order_by(EvaluationCase.created_at)
        )
    ]


@router.post("/evaluations/datasets/{dataset_id}/runs", response_model=EvaluationRunRead, status_code=202)
def start_evaluation(dataset_id: str, session: Session = Depends(get_session)):
    dataset = session.get(EvaluationDataset, dataset_id)
    if not dataset:
        raise HTTPException(404, "评测集不存在")
    kb = session.get(KnowledgeBase, dataset.knowledge_base_id)
    chat = _default_profile(session, "chat")
    embedding = session.get(ModelProfile, kb.embedding_profile_id) if kb else None
    run = EvaluationRun(
        dataset_id=dataset_id,
        config_json=json.dumps(
            {
                "chat_model": chat.model,
                "embedding_model": embedding.model if embedding else None,
                "evidence_threshold": kb.evidence_threshold if kb else None,
                "retrieval": {"vector_top_k": 40, "fts_top_k": 40, "rerank_top_k": 20},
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
