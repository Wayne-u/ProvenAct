from __future__ import annotations

from collections import defaultdict, deque

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ...database import SessionLocal
from ...models import (
    Document,
    DocumentFolder,
    DocumentFolderMembership,
    KnowledgeBase,
)


def system_folders(session: Session, knowledge_base_id: str) -> dict[str, DocumentFolder]:
    folders = list(
        session.scalars(
            select(DocumentFolder).where(DocumentFolder.knowledge_base_id == knowledge_base_id)
        )
    )

    def find(name: str, parent_id: str | None) -> DocumentFolder | None:
        return next(
            (item for item in folders if item.name == name and item.parent_id == parent_id), None
        )

    unfiled = find("未分类", None)
    if not unfiled:
        unfiled = DocumentFolder(knowledge_base_id=knowledge_base_id, name="未分类", is_system=True)
        session.add(unfiled)
        session.flush()
        folders.append(unfiled)
    zotero = find("Zotero", None)
    if not zotero:
        zotero = DocumentFolder(
            knowledge_base_id=knowledge_base_id,
            name="Zotero",
            source_kind="zotero",
            is_system=True,
        )
        session.add(zotero)
        session.flush()
        folders.append(zotero)
    zotero_unfiled = find("未分类", zotero.id)
    if not zotero_unfiled:
        zotero_unfiled = DocumentFolder(
            knowledge_base_id=knowledge_base_id,
            parent_id=zotero.id,
            name="未分类",
            source_kind="zotero",
            is_system=True,
        )
        session.add(zotero_unfiled)
        session.flush()
    return {"unfiled": unfiled, "zotero": zotero, "zotero_unfiled": zotero_unfiled}


def add_memberships(session: Session, document_ids: list[str], folder_ids: list[str]) -> None:
    if not document_ids or not folder_ids:
        return
    existing = {
        (item.document_id, item.folder_id)
        for item in session.scalars(
            select(DocumentFolderMembership).where(
                DocumentFolderMembership.document_id.in_(document_ids),
                DocumentFolderMembership.folder_id.in_(folder_ids),
            )
        )
    }
    session.add_all(
        DocumentFolderMembership(document_id=document_id, folder_id=folder_id)
        for document_id in document_ids
        for folder_id in folder_ids
        if (document_id, folder_id) not in existing
    )


def ensure_document_membership(session: Session, document: Document) -> None:
    current = session.scalar(
        select(DocumentFolderMembership.id).where(
            DocumentFolderMembership.document_id == document.id
        )
    )
    if current:
        return
    folders = system_folders(session, document.knowledge_base_id)
    target = folders["zotero_unfiled"] if document.source_type == "zotero" else folders["unfiled"]
    add_memberships(session, [document.id], [target.id])


def initialize_folder_structure() -> None:
    with SessionLocal() as session:
        for kb_id in session.scalars(select(KnowledgeBase.id)):
            system_folders(session, kb_id)
        for document in session.scalars(select(Document)):
            ensure_document_membership(session, document)
        session.commit()


def descendant_folder_ids(session: Session, knowledge_base_id: str, roots: list[str]) -> list[str]:
    if not roots:
        return []
    folders = list(
        session.scalars(
            select(DocumentFolder).where(DocumentFolder.knowledge_base_id == knowledge_base_id)
        )
    )
    known = {item.id for item in folders}
    if invalid := set(roots) - known:
        raise ValueError(f"文件夹不属于当前知识库：{', '.join(sorted(invalid))}")
    children: dict[str | None, list[str]] = defaultdict(list)
    for item in folders:
        children[item.parent_id].append(item.id)
    selected: set[str] = set()
    queue = deque(roots)
    while queue:
        folder_id = queue.popleft()
        if folder_id in selected:
            continue
        selected.add(folder_id)
        queue.extend(children.get(folder_id, []))
    return list(selected)


def scoped_document_ids(
    session: Session, knowledge_base_id: str, folder_ids: list[str]
) -> list[str] | None:
    if not folder_ids:
        return None
    descendants = descendant_folder_ids(session, knowledge_base_id, folder_ids)
    return list(
        session.scalars(
            select(DocumentFolderMembership.document_id)
            .join(Document, Document.id == DocumentFolderMembership.document_id)
            .where(
                Document.knowledge_base_id == knowledge_base_id,
                DocumentFolderMembership.folder_id.in_(descendants),
            )
            .distinct()
        )
    )


def remove_folder_memberships(session: Session, folder_ids: list[str]) -> None:
    document_ids = list(
        session.scalars(
            select(DocumentFolderMembership.document_id)
            .where(DocumentFolderMembership.folder_id.in_(folder_ids))
            .distinct()
        )
    )
    session.execute(
        delete(DocumentFolderMembership).where(DocumentFolderMembership.folder_id.in_(folder_ids))
    )
    for document in session.scalars(select(Document).where(Document.id.in_(document_ids))):
        ensure_document_membership(session, document)


def folder_delete_impact(session: Session, knowledge_base_id: str, folder_id: str) -> dict:
    """分析删除文件夹会影响哪些资料，返回独占资料和共享资料的 ID。"""
    folder_ids = descendant_folder_ids(session, knowledge_base_id, [folder_id])
    document_ids = list(
        session.scalars(
            select(DocumentFolderMembership.document_id)
            .where(DocumentFolderMembership.folder_id.in_(folder_ids))
            .distinct()
        )
    )
    exclusive: list[str] = []
    shared: list[str] = []
    for doc_id in document_ids:
        other_count = session.scalar(
            select(func.count(DocumentFolderMembership.id)).where(
                DocumentFolderMembership.document_id == doc_id,
                DocumentFolderMembership.folder_id.notin_(folder_ids),
            )
        )
        if other_count and other_count > 0:
            shared.append(doc_id)
        else:
            exclusive.append(doc_id)
    return {
        "folder_ids": folder_ids,
        "document_ids": document_ids,
        "exclusive_document_ids": exclusive,
        "shared_document_ids": shared,
        "total_documents": len(document_ids),
        "shared_count": len(shared),
    }


def exclusive_documents(session: Session, folder_ids: list[str], document_ids: list[str]) -> list[str]:
    """从资料列表中过滤出仅属于这些文件夹的资料。"""
    result: list[str] = []
    for doc_id in document_ids:
        other_count = session.scalar(
            select(func.count(DocumentFolderMembership.id)).where(
                DocumentFolderMembership.document_id == doc_id,
                DocumentFolderMembership.folder_id.notin_(folder_ids),
            )
        )
        if not other_count:
            result.append(doc_id)
    return result
