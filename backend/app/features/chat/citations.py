from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...persistence.models import Document, DocumentFolder, KnowledgeBase


def mark_deleted_sources(
    session: Session, citations: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    knowledge_base_ids = {
        item.get("knowledge_base_id")
        for item in citations
        if item.get("source_type") == "document" and item.get("knowledge_base_id")
    }
    existing = set(
        session.scalars(
            select(KnowledgeBase.id).where(KnowledgeBase.id.in_(knowledge_base_ids))
        )
    ) if knowledge_base_ids else set()
    document_ids = {
        item.get("document_id")
        for item in citations
        if item.get("source_type") == "document" and item.get("document_id")
    }
    existing_documents = {
        document_id: knowledge_base_id
        for document_id, knowledge_base_id in session.execute(
            select(Document.id, Document.knowledge_base_id).where(
                Document.id.in_(document_ids),
                Document.deleted_at.is_(None),
            )
        )
    } if document_ids else {}
    result = []
    for item in citations:
        citation = dict(item)
        if citation.get("source_type") == "document":
            knowledge_base_id = citation.get("knowledge_base_id")
            document_id = citation.get("document_id")
            citation["source_deleted"] = (
                knowledge_base_id not in existing
                or bool(
                    document_id
                    and existing_documents.get(document_id) != knowledge_base_id
                )
            )
        result.append(citation)
    return result


def mark_deleted_references(
    session: Session, references: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    knowledge_base_ids = {
        item.get("knowledge_base_id")
        for item in references
        if item.get("kind") in {"knowledge_base", "knowledge_folder"}
        and item.get("knowledge_base_id")
    }
    folder_ids = {
        item.get("folder_id")
        for item in references
        if item.get("kind") == "knowledge_folder" and item.get("folder_id")
    }
    existing_knowledge_bases = set(
        session.scalars(
            select(KnowledgeBase.id).where(KnowledgeBase.id.in_(knowledge_base_ids))
        )
    ) if knowledge_base_ids else set()
    existing_folders = set(
        session.scalars(
            select(DocumentFolder.id).where(
                DocumentFolder.id.in_(folder_ids),
                DocumentFolder.deleted_at.is_(None),
            )
        )
    ) if folder_ids else set()
    result: list[dict[str, Any]] = []
    for item in references:
        reference = dict(item)
        if reference.get("kind") in {"knowledge_base", "knowledge_folder"}:
            reference["source_deleted"] = (
                reference.get("knowledge_base_id") not in existing_knowledge_bases
            )
        if reference.get("kind") == "knowledge_folder":
            reference["folder_deleted"] = (
                reference.get("folder_id") not in existing_folders
            )
        result.append(reference)
    return result


def used_citations(
    answer: str, citations: list[dict[str, Any]]
) -> tuple[str, list[dict[str, Any]]]:
    by_id = {item.get("evidence_id"): item for item in citations if item.get("evidence_id")}
    order: list[str] = []
    for match in re.finditer(r"\[E(\d+)\]", answer):
        evidence_id = f"E{match.group(1)}"
        if evidence_id in by_id and evidence_id not in order:
            order.append(evidence_id)
    indexes = {evidence_id: index for index, evidence_id in enumerate(order, 1)}

    def replace(match: re.Match[str]) -> str:
        evidence_id = f"E{match.group(1)}"
        return f"[{indexes[evidence_id]}]" if evidence_id in indexes else ""

    rendered = re.sub(r"\[E(\d+)\]", replace, answer)
    selected = []
    for evidence_id in order:
        citation = dict(by_id[evidence_id])
        citation["index"] = indexes[evidence_id]
        selected.append(citation)
    return rendered.strip(), selected
