from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...config import get_settings
from ...models import Document
from ...vector_store import VectorStore
from ..rag.retrieval import retrieve
from ..rag.folders import scoped_document_ids
from .models import AgentTask


class SearchKnowledgeBase(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    document_ids: list[str] = Field(
        default_factory=list,
        max_length=50,
        description="可选；只能逐字复制当前步骤上下文或工具结果中的 document_id",
    )
    max_results: int = Field(default=8, ge=1, le=12)


class ListDocuments(BaseModel):
    name_contains: str = Field(default="", max_length=200)
    source_type: str | None = Field(default=None, max_length=32)
    max_results: int = Field(default=30, ge=1, le=50)


class DocumentId(BaseModel):
    document_id: str = Field(description="只能逐字复制当前步骤上下文或工具结果中的 document_id")


class SearchDocumentText(BaseModel):
    document_ids: list[str] = Field(
        min_length=1,
        max_length=20,
        description="只能逐字复制当前步骤上下文或工具结果中的 document_id",
    )
    query: str = Field(min_length=2, max_length=200)
    case_sensitive: bool = False
    max_results: int = Field(default=20, ge=1, le=30)


class ReadDocumentSection(BaseModel):
    document_id: str = Field(description="只能逐字复制当前步骤上下文或工具结果中的 document_id")
    page: int | None = Field(default=None, ge=1)
    section: str | None = Field(default=None, max_length=300)
    max_chars: int = Field(default=8000, ge=500, le=12000)


class CompleteResearchStep(BaseModel):
    outcome: str = Field(pattern="^(completed|insufficient)$")
    summary: str = Field(min_length=20, max_length=2000)


TOOL_MODELS: dict[str, type[BaseModel]] = {
    "search_knowledge_base": SearchKnowledgeBase,
    "list_documents": ListDocuments,
    "get_document_metadata": DocumentId,
    "list_document_sections": DocumentId,
    "search_document_text": SearchDocumentText,
    "read_document_section": ReadDocumentSection,
    "complete_research_step": CompleteResearchStep,
}


class ToolInputError(ValueError):
    """A recoverable tool-call error that the model can correct."""


def without_reference_section(content: str) -> str:
    heading = r"^#{1,6}\s*(?:\*{1,2})?\s*(?:引用清单|可追溯引用)\s*(?:\*{1,2})?\s*$"
    return re.split(heading, content, maxsplit=1, flags=re.MULTILINE)[0].rstrip()


def tool_definitions() -> list[dict[str, Any]]:
    descriptions = {
        "search_knowledge_base": "在当前知识库进行混合语义与全文检索。",
        "list_documents": "列出并筛选当前知识库的文献。",
        "get_document_metadata": "读取一篇文献的可用元数据。",
        "list_document_sections": "列出一篇文献可读取的页码和章节。",
        "search_document_text": "在指定文献正文中精确搜索词语或短语。",
        "read_document_section": "按页码或章节读取指定文献正文。",
        "complete_research_step": "提交当前研究步骤的结果；证据充分用 completed，否则用 insufficient。",
    }
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": descriptions[name],
                "parameters": model.model_json_schema(),
            },
        }
        for name, model in TOOL_MODELS.items()
    ]


def _document(session: Session, task: AgentTask, document_id: str) -> Document:
    document = session.get(Document, document_id)
    if not document:
        raise ToolInputError(
            "文档 ID 不存在；请先调用 list_documents 或 search_knowledge_base，"
            "并逐字复制其返回的 document_id"
        )
    if document.knowledge_base_id != task.knowledge_base_id:
        raise ToolInputError("文档不属于当前 Agent 的知识库")
    folder_ids = json.loads(task.retrieval_folder_ids_json or "[]")
    allowed = scoped_document_ids(session, task.knowledge_base_id, folder_ids)
    if allowed is not None and document_id not in allowed:
        raise ToolInputError("文档不属于当前 Agent 的 @文件夹范围")
    return document


def _citation(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "document_id": row["document_id"],
        "document_name": row["document_name"],
        "page": row.get("page") or row.get("page_start"),
        "section": row.get("section") or row.get("heading_path") or None,
        "locator": row.get("locator") or None,
        "excerpt": row["text"][:700],
    }


async def execute_tool(
    session: Session, task: AgentTask, name: str, arguments: dict[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    model = TOOL_MODELS.get(name)
    if not model:
        raise ToolInputError("工具不在白名单中")
    try:
        params = model.model_validate(arguments)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in exc.errors()
        )
        raise ToolInputError(f"工具参数无效：{details}") from exc
    citations: list[dict[str, Any]] = []

    if isinstance(params, CompleteResearchStep):
        return {"outcome": params.outcome, "summary": params.summary.strip()}, []

    store = VectorStore(get_settings().lance_dir)

    if isinstance(params, SearchKnowledgeBase):
        trace = await retrieve(
            session,
            task.knowledge_base_id,
            params.query,
            chat_profile_id=task.model_profile_id,
            retrieval_folder_ids=json.loads(task.retrieval_folder_ids_json or "[]"),
        )
        hits = trace.selected_evidence
        if params.document_ids:
            allowed = set(params.document_ids)
            for document_id in allowed:
                _document(session, task, document_id)
            hits = [hit for hit in hits if hit.document_id in allowed]
        rows = [hit.model_dump() for hit in hits[: params.max_results]]
        citations = [_citation(row) for row in rows]
        return {"query": trace.standalone_question, "results": citations}, citations

    if isinstance(params, ListDocuments):
        query = select(Document).where(
            Document.knowledge_base_id == task.knowledge_base_id,
            Document.status == "succeeded",
        )
        if params.name_contains:
            query = query.where(Document.name.contains(params.name_contains))
        if params.source_type:
            query = query.where(Document.source_type == params.source_type)
        allowed = scoped_document_ids(
            session,
            task.knowledge_base_id,
            json.loads(task.retrieval_folder_ids_json or "[]"),
        )
        if allowed is not None:
            query = query.where(Document.id.in_(allowed))
        documents = list(session.scalars(query.order_by(Document.name).limit(params.max_results)))
        return {
            "documents": [
                {"document_id": item.id, "name": item.name, "source_type": item.source_type}
                for item in documents
            ]
        }, []

    if isinstance(params, DocumentId):
        document = _document(session, task, params.document_id)
        if name == "get_document_metadata":
            return {
                "document_id": document.id,
                "name": document.name,
                "source_type": document.source_type,
                "source_uri": document.source_uri,
                "mime_type": document.mime_type,
                "chunk_count": document.chunk_count,
            }, []
        chunks = await asyncio.to_thread(store.document_chunks, task.knowledge_base_id, document.id)
        sections = []
        seen = set()
        for row in chunks:
            key = (
                row.get("page_start"),
                row.get("heading_path") or row.get("locator"),
            )
            if key not in seen:
                seen.add(key)
                sections.append({"page": key[0], "section": key[1]})
        return {"document_id": document.id, "sections": sections[:500]}, []

    if isinstance(params, SearchDocumentText):
        needle = params.query if params.case_sensitive else params.query.casefold()
        results = []
        for document_id in params.document_ids:
            _document(session, task, document_id)
            chunks = await asyncio.to_thread(
                store.document_chunks, task.knowledge_base_id, document_id
            )
            for row in chunks:
                haystack = row["text"] if params.case_sensitive else row["text"].casefold()
                if needle in haystack:
                    results.append(_citation(row))
                    if len(results) >= params.max_results:
                        break
            if len(results) >= params.max_results:
                break
        return {"query": params.query, "results": results}, results

    if isinstance(params, ReadDocumentSection):
        document = _document(session, task, params.document_id)
        chunks = await asyncio.to_thread(store.document_chunks, task.knowledge_base_id, document.id)
        selected = [
            row
            for row in chunks
            if (params.page is None or row.get("page_start") == params.page)
            and (
                not params.section
                or params.section.casefold() in (row.get("heading_path") or "").casefold()
            )
        ]
        text = "\n\n".join(row["text"] for row in selected)[: params.max_chars]
        citations = [_citation(row) for row in selected[:20]]
        return {"document_id": document.id, "name": document.name, "text": text}, citations

    raise ToolInputError("工具未实现")


def compact_tool_result(result: dict[str, Any], max_chars: int = 14000) -> str:
    return json.dumps(result, ensure_ascii=False, default=str)[:max_chars]
