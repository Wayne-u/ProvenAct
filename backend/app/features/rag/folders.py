from __future__ import annotations

from collections import defaultdict, deque

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...database import SessionLocal
from ...models import (
    Document,
    DocumentFolder,
    DocumentTag,
    DocumentTagAssignment,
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


def set_primary_folder(session: Session, documents: list[Document], folder_id: str) -> None:
    folder = session.get(DocumentFolder, folder_id)
    if not folder or folder.deleted_at:
        raise ValueError("目标文件夹不存在")
    for document in documents:
        if document.knowledge_base_id != folder.knowledge_base_id:
            raise ValueError("不能跨知识库移动资料")
        document.primary_folder_id = folder.id


def _add_folder_tags(session: Session, documents: list[Document], folders: list[DocumentFolder]) -> None:
    for folder in folders:
        if folder.is_system:
            continue
        tag = session.scalar(
            select(DocumentTag).where(
                DocumentTag.knowledge_base_id == folder.knowledge_base_id,
                DocumentTag.name == folder.name,
            )
        )
        if not tag:
            tag = DocumentTag(knowledge_base_id=folder.knowledge_base_id, name=folder.name)
            session.add(tag)
            session.flush()
        for document in documents:
            exists = session.scalar(
                select(DocumentTagAssignment.id).where(
                    DocumentTagAssignment.document_id == document.id,
                    DocumentTagAssignment.tag_id == tag.id,
                )
            )
            if not exists:
                session.add(DocumentTagAssignment(document_id=document.id, tag_id=tag.id))


def add_memberships(session: Session, document_ids: list[str], folder_ids: list[str]) -> None:
    """Compatibility adapter: first folder becomes primary, additional folders become tags."""
    if not document_ids or not folder_ids:
        return
    documents = list(session.scalars(select(Document).where(Document.id.in_(document_ids))))
    folders = list(session.scalars(select(DocumentFolder).where(DocumentFolder.id.in_(folder_ids))))
    by_id = {folder.id: folder for folder in folders}
    ordered = [by_id[folder_id] for folder_id in folder_ids if folder_id in by_id]
    if not ordered:
        raise ValueError("目标文件夹不存在")
    set_primary_folder(session, documents, ordered[0].id)
    _add_folder_tags(session, documents, ordered[1:])


def ensure_document_membership(session: Session, document: Document) -> None:
    if document.primary_folder_id:
        return
    folders = system_folders(session, document.knowledge_base_id)
    target = folders["zotero_unfiled"] if document.source_type == "zotero" else folders["unfiled"]
    document.primary_folder_id = target.id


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
            select(DocumentFolder).where(
                DocumentFolder.knowledge_base_id == knowledge_base_id,
                DocumentFolder.deleted_at.is_(None),
            )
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
    session: Session,
    knowledge_base_id: str,
    folder_ids: list[str],
    tag_ids: list[str] | None = None,
) -> list[str] | None:
    query = select(Document.id).where(
        Document.knowledge_base_id == knowledge_base_id,
        Document.deleted_at.is_(None),
    )
    if folder_ids:
        query = query.where(
            Document.primary_folder_id.in_(
                descendant_folder_ids(session, knowledge_base_id, folder_ids)
            )
        )
    if tag_ids:
        query = query.where(
            Document.id.in_(
                select(DocumentTagAssignment.document_id).where(
                    DocumentTagAssignment.tag_id.in_(tag_ids)
                )
            )
        )
    return list(session.scalars(query))


def remove_folder_memberships(session: Session, folder_ids: list[str]) -> None:
    documents = list(
        session.scalars(select(Document).where(Document.primary_folder_id.in_(folder_ids)))
    )
    for document in documents:
        document.primary_folder_id = None
        ensure_document_membership(session, document)
