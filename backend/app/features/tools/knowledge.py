from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...persistence.database import SessionLocal
from ...persistence.models import Document, KnowledgeBase
from ...persistence.vector_store import VectorStore
from app.features.rag.runtime import RagUnavailable, rag_runtime
from ...runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolResult,
    ToolSpec,
)
from ...runtime.tools.errors import ToolFailure
from ..rag.capabilities import retrieval_capability
from ..rag.folders import scoped_document_ids
from ..rag.retrieval import retrieve


class ListDocumentsInput(BaseModel):
    knowledge_base_id: str
    name_contains: str = Field(default="", max_length=200)
    source_type: str | None = Field(default=None, max_length=32)
    max_results: int = Field(default=30, ge=1, le=50)


class SearchKnowledgeInput(BaseModel):
    knowledge_base_id: str
    query: str = Field(min_length=2, max_length=500)
    document_ids: list[str] = Field(default_factory=list, max_length=20)
    max_results: int = Field(default=8, ge=1, le=12)


class DocumentInput(BaseModel):
    document_id: str


class SearchDocumentInput(BaseModel):
    document_ids: list[str] = Field(min_length=1, max_length=20)
    query: str = Field(min_length=2, max_length=300)
    mode: Literal["exact", "semantic"] = "semantic"
    max_results: int = Field(default=12, ge=1, le=20)


class ReadSectionInput(BaseModel):
    document_id: str
    page: int | None = Field(default=None, ge=1)
    section: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def require_locator(self) -> "ReadSectionInput":
        if self.page is None and not self.section:
            raise ValueError("page 和 section 至少提供一个")
        return self


@dataclass(frozen=True)
class KnowledgeScope:
    knowledge_base_id: str
    knowledge_base_name: str
    retrieval_folder_ids: tuple[str, ...]
    model_profile_id: str


def _allowed_document_ids(session: Session, scope: KnowledgeScope) -> set[str]:
    return set(
        scoped_document_ids(
            session,
            scope.knowledge_base_id,
            list(scope.retrieval_folder_ids),
        )
        or []
    )


async def _wait_for_rag(session: Session, scope: KnowledgeScope) -> None:
    knowledge_base = session.get(KnowledgeBase, scope.knowledge_base_id)
    if not knowledge_base:
        raise ToolFailure("知识库不存在", retryable=False)
    if not retrieval_capability(session, knowledge_base).embedding_configured:
        raise RuntimeError("当前知识库未配置可用的 Embedding")
    try:
        await rag_runtime.wait_ready()
    except RagUnavailable as exc:
        raise RuntimeError(str(exc)) from exc


def _scope(scopes: tuple[KnowledgeScope, ...], knowledge_base_id: str) -> KnowledgeScope:
    for scope in scopes:
        if scope.knowledge_base_id == knowledge_base_id:
            return scope
    raise ToolFailure("知识库不属于当前运行范围", retryable=False)


def _document(
    session: Session, scopes: tuple[KnowledgeScope, ...], document_id: str
) -> tuple[Document, KnowledgeScope]:
    document = session.get(Document, document_id)
    if not document or document.deleted_at is not None:
        raise ToolFailure("文档不存在", retryable=False)
    scope = _scope(scopes, document.knowledge_base_id)
    if document_id not in _allowed_document_ids(session, scope):
        raise ToolFailure("文档不属于当前检索范围", retryable=False)
    return document, scope


def _citation(row: dict, scope: KnowledgeScope) -> dict:
    return {
        "source_type": "document",
        "knowledge_base_id": scope.knowledge_base_id,
        "knowledge_base_name": scope.knowledge_base_name,
        "chunk_id": row.get("chunk_id") or "",
        "document_id": row["document_id"],
        "document_name": row["document_name"],
        "page": row.get("page") or row.get("page_start"),
        "section": row.get("section") or row.get("heading_path") or None,
        "locator": row.get("locator") or None,
        "excerpt": (row.get("support_text") or row.get("text") or "")[:900],
        "score": float(row.get("rerank_score") or row.get("score") or 0),
    }


def _duration(milliseconds: int) -> str:
    return f"{milliseconds / 1000:.1f} 秒"


def _context_key(name: str, value: BaseModel) -> str:
    arguments = json.dumps(
        value.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return f"{name}:{arguments}"


async def list_documents(
    session: Session, scopes: tuple[KnowledgeScope, ...], value: BaseModel
) -> ToolResult:
    params = ListDocumentsInput.model_validate(value)
    scope = _scope(scopes, params.knowledge_base_id)
    await _wait_for_rag(session, scope)
    query = select(Document).where(
        Document.knowledge_base_id == scope.knowledge_base_id,
        Document.status == "succeeded",
        Document.deleted_at.is_(None),
        Document.id.in_(_allowed_document_ids(session, scope)),
    )
    if params.name_contains:
        query = query.where(Document.name.contains(params.name_contains))
    if params.source_type:
        query = query.where(Document.source_type == params.source_type)
    documents = list(session.scalars(query.order_by(Document.name).limit(params.max_results)))
    rows = [
        {
            "document_id": item.id,
            "name": item.name,
            "source_type": item.source_type,
            "chunk_count": item.chunk_count,
        }
        for item in documents
    ]
    return ToolResult(
        {"documents": rows},
        f"找到 {len(rows)} 篇文档",
        [DisplayField("文档数量", str(len(rows)))],
        context_key=_context_key("list_documents", params),
    )


async def search_knowledge(
    session: Session, scopes: tuple[KnowledgeScope, ...], value: BaseModel
) -> ToolResult:
    params = SearchKnowledgeInput.model_validate(value)
    scope = _scope(scopes, params.knowledge_base_id)
    await _wait_for_rag(session, scope)
    for document_id in params.document_ids:
        document, _ = _document(session, scopes, document_id)
        if document.knowledge_base_id != scope.knowledge_base_id:
            raise ToolFailure("限定文档不属于指定知识库", retryable=False)
    trace = await retrieve(
        session,
        scope.knowledge_base_id,
        params.query,
        chat_profile_id=scope.model_profile_id,
        retrieval_folder_ids=list(scope.retrieval_folder_ids),
        deterministic=True,
        document_ids=params.document_ids or None,
        evidence_budget=get_settings().agent_tool_result_max_tokens,
    )
    citations = [
        _citation(item.model_dump(), scope)
        for item in trace.selected_evidence[: params.max_results]
    ]
    return ToolResult(
        {"query": params.query, "results": citations},
        f"检索到 {len(citations)} 条候选证据",
        [
            DisplayField("候选证据", str(len(citations))),
            DisplayField(
                "主要文档",
                list(dict.fromkeys(item["document_name"] for item in citations))[:6],
            ),
            DisplayField("混合召回耗时", _duration(trace.timings.get("retrieval_ms", 0))),
            DisplayField("Rerank 耗时", _duration(trace.timings.get("rerank_ms", 0))),
        ],
        citations,
        context_key=_context_key("search_knowledge_base", params),
        model_usages=trace.model_calls,
    )


async def list_sections(
    session: Session, scopes: tuple[KnowledgeScope, ...], value: BaseModel
) -> ToolResult:
    params = DocumentInput.model_validate(value)
    document, scope = _document(session, scopes, params.document_id)
    await _wait_for_rag(session, scope)
    store = VectorStore(get_settings().lance_dir)
    chunks = await asyncio.to_thread(store.document_chunks, scope.knowledge_base_id, document.id)
    sections = []
    seen = set()
    for row in chunks:
        key = (row.get("page_start"), row.get("heading_path") or row.get("locator"))
        if key in seen:
            continue
        seen.add(key)
        sections.append({"page": key[0], "section": key[1]})
    return ToolResult(
        {"document_id": document.id, "document_name": document.name, "sections": sections[:500]},
        f"读取到 {len(sections)} 个章节定位",
        [DisplayField("文档", document.name), DisplayField("章节数量", str(len(sections)))],
        context_key=_context_key("list_document_sections", params),
    )


async def search_document(
    session: Session, scopes: tuple[KnowledgeScope, ...], value: BaseModel
) -> ToolResult:
    params = SearchDocumentInput.model_validate(value)
    located = [_document(session, scopes, document_id) for document_id in params.document_ids]
    documents = [item[0] for item in located]
    knowledge_scopes = {item[1] for item in located}
    if len(knowledge_scopes) != 1:
        raise ToolFailure("单次文档检索只能限定同一知识库中的文档")
    scope = knowledge_scopes.pop()
    await _wait_for_rag(session, scope)
    if params.mode == "semantic":
        trace = await retrieve(
            session,
            scope.knowledge_base_id,
            params.query,
            chat_profile_id=scope.model_profile_id,
            retrieval_folder_ids=list(scope.retrieval_folder_ids),
            deterministic=True,
            document_ids=params.document_ids,
            evidence_budget=get_settings().agent_tool_result_max_tokens,
        )
        citations = [
            _citation(item.model_dump(), scope)
            for item in trace.selected_evidence[: params.max_results]
        ]
    else:
        store = VectorStore(get_settings().lance_dir)
        needle = params.query.casefold()
        citations = []
        for document in documents:
            chunks = await asyncio.to_thread(
                store.document_chunks, scope.knowledge_base_id, document.id
            )
            for row in chunks:
                if needle in row["text"].casefold():
                    citations.append(_citation(row, scope))
                    if len(citations) >= params.max_results:
                        break
            if len(citations) >= params.max_results:
                break
    return ToolResult(
        {"query": params.query, "mode": params.mode, "results": citations},
        f"在指定文档中找到 {len(citations)} 条证据",
        [
            DisplayField("检索方式", "精确匹配" if params.mode == "exact" else "语义检索"),
            DisplayField("候选证据", str(len(citations))),
        ],
        citations,
        context_key=_context_key("search_document", params),
        model_usages=trace.model_calls if params.mode == "semantic" else [],
    )


async def read_section(
    session: Session, scopes: tuple[KnowledgeScope, ...], value: BaseModel
) -> ToolResult:
    params = ReadSectionInput.model_validate(value)
    document, scope = _document(session, scopes, params.document_id)
    await _wait_for_rag(session, scope)
    store = VectorStore(get_settings().lance_dir)
    chunks = await asyncio.to_thread(store.document_chunks, scope.knowledge_base_id, document.id)
    selected = [
        row
        for row in chunks
        if (params.page is None or row.get("page_start") == params.page)
        and (
            not params.section
            or params.section.casefold() in (row.get("heading_path") or "").casefold()
        )
    ]
    citations = [_citation(row, scope) for row in selected[:20]]
    text = "\n\n".join(row["text"] for row in selected)
    return ToolResult(
        {"document_id": document.id, "document_name": document.name, "text": text},
        f"读取 {document.name} 的 {len(selected)} 个正文片段",
        [
            DisplayField("文档", document.name),
            DisplayField("位置", params.section or f"第 {params.page} 页"),
            DisplayField("正文片段", str(len(selected))),
        ],
        citations,
        context_key=_context_key("read_document_section", params),
    )


def _fields(*names: tuple[str, str]):
    def formatter(value: BaseModel) -> list[DisplayField]:
        result = []
        for attribute, label in names:
            current = getattr(value, attribute, None)
            if current not in (None, "", []):
                result.append(
                    DisplayField(label, current if isinstance(current, list) else str(current))
                )
        return result

    return formatter


SessionToolHandler = Callable[
    [Session, tuple[KnowledgeScope, ...], BaseModel], Awaitable[ToolResult]
]


def _session_handler(scopes: tuple[KnowledgeScope, ...], handler: SessionToolHandler):
    async def invoke(_context: ToolContext, value: BaseModel) -> ToolResult:
        with SessionLocal() as session:
            return await handler(session, scopes, value)

    return invoke


def knowledge_tools(scopes: tuple[KnowledgeScope, ...]) -> list[ToolSpec]:
    if not scopes:
        return []
    return [
            ToolSpec(
                "list_documents",
                "列出文档",
                "需要确认当前范围有哪些文档或按名称、来源筛选文档时使用；不返回正文证据。",
                ListDocumentsInput,
                _session_handler(scopes, list_documents),
                _fields(
                    ("knowledge_base_id", "知识库 ID"),
                    ("name_contains", "名称包含"),
                    ("source_type", "资料类型"),
                ),
                cache_scope="run",
            ),
            ToolSpec(
                "search_knowledge_base",
                "搜索知识库",
                "问题依赖知识库事实但尚未锁定文档时使用，返回可引用的候选证据。",
                SearchKnowledgeInput,
                _session_handler(scopes, search_knowledge),
                _fields(
                    ("knowledge_base_id", "知识库 ID"),
                    ("query", "检索词"),
                    ("document_ids", "限定文档"),
                ),
                result_kind="evidence",
                cache_scope="run",
            ),
            ToolSpec(
                "list_document_sections",
                "查看文档章节",
                "已知文档且需要定位可读取的章节或页码时使用；不返回正文证据。",
                DocumentInput,
                _session_handler(scopes, list_sections),
                _fields(("document_id", "文档 ID")),
                cache_scope="run",
            ),
            ToolSpec(
                "search_document",
                "搜索指定文档",
                "已锁定一篇或多篇文档，需要在其中精确匹配或语义检索证据时使用。",
                SearchDocumentInput,
                _session_handler(scopes, search_document),
                _fields(
                    ("query", "检索词"),
                    ("mode", "检索方式"),
                    ("document_ids", "文档 ID"),
                ),
                result_kind="evidence",
                cache_scope="run",
            ),
            ToolSpec(
                "read_document_section",
                "读取文档章节",
                "已知文档和页码或章节，需要读取该位置的连续正文证据时使用。",
                ReadSectionInput,
                _session_handler(scopes, read_section),
                _fields(
                    ("document_id", "文档 ID"),
                    ("page", "页码"),
                    ("section", "章节"),
                ),
                result_kind="evidence",
                cache_scope="run",
            ),
    ]
