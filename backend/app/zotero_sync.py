from __future__ import annotations

import hashlib
import mimetypes
import re
import shutil
from pathlib import Path
from urllib.parse import unquote, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .features.rag.folders import add_memberships, ensure_document_membership, system_folders
from .models import (
    Document,
    DocumentFolder,
    DocumentFolderMembership,
    IngestionJob,
    KnowledgeBase,
)


settings = get_settings()
ZOTERO_BASE_URL = "http://127.0.0.1:23119/api/users/0"

# 按知识库记录的 Zotero 同步取消请求
_zotero_cancel_flags: set[str] = set()


class ZoteroUnavailable(Exception):
    pass


class ZoteroCanceled(ZoteroUnavailable):
    """用户主动取消同步。"""

    pass


def request_zotero_cancel(knowledge_base_id: str) -> None:
    _zotero_cancel_flags.add(str(knowledge_base_id))


def clear_zotero_cancel(knowledge_base_id: str) -> None:
    _zotero_cancel_flags.discard(str(knowledge_base_id))


def is_zotero_canceled(knowledge_base_id: str) -> bool:
    return str(knowledge_base_id) in _zotero_cancel_flags


def _safe_name(name: str) -> str:
    return re.sub(r"[^\w.()\-\u4e00-\u9fff]+", "_", name).strip("_.")[:180] or "zotero"


def _metadata_markdown(item: dict, notes: list[dict]) -> str:
    data = item.get("data", {})
    creators = [
        " ".join(part for part in (creator.get("firstName"), creator.get("lastName")) if part)
        or creator.get("name", "")
        for creator in data.get("creators", [])
    ]
    fields = [
        ("标题", data.get("title")),
        ("作者", ", ".join(filter(None, creators))),
        ("日期", data.get("date")),
        ("期刊/出版物", data.get("publicationTitle") or data.get("publisher")),
        ("DOI", data.get("DOI")),
        ("URL", data.get("url")),
    ]
    lines = [f"# {data.get('title') or item.get('key')}", ""]
    lines.extend(f"- **{label}**：{value}" for label, value in fields if value)
    if abstract := data.get("abstractNote"):
        lines.extend(["", "## 摘要", "", abstract])
    for note in notes:
        html = note.get("data", {}).get("note", "")
        if html:
            from bs4 import BeautifulSoup

            text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
            if text:
                lines.extend(["", "## Zotero 笔记", "", text])
    return "\n".join(lines).strip() + "\n"


class ZoteroClient:
    def __init__(self) -> None:
        self.client = httpx.AsyncClient(timeout=20, headers={"Zotero-API-Version": "3"})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        await self.client.aclose()

    async def _response(self, path: str) -> httpx.Response:
        try:
            response = await self.client.get(f"{ZOTERO_BASE_URL}/{path.lstrip('/')}")
            response.raise_for_status()
            return response
        except httpx.HTTPError as exc:
            raise ZoteroUnavailable(
                "无法连接 Zotero，请先启动 Zotero 桌面程序并启用本地 API"
            ) from exc

    async def _json(self, path: str):
        response = await self._response(path)
        try:
            return response.json()
        except ValueError as exc:
            raise ZoteroUnavailable(f"Zotero API 返回了无效数据：{path}") from exc

    async def top_items(self) -> list[dict]:
        return await self._paged("items/top")

    async def _paged(self, path: str) -> list[dict]:
        items: list[dict] = []
        start = 0
        while True:
            separator = "&" if "?" in path else "?"
            page = await self._json(f"{path}{separator}limit=100&start={start}")
            items.extend(page)
            if len(page) < 100:
                return items
            start += len(page)

    async def collections(self) -> list[dict]:
        return await self._paged("collections")

    async def collection_items(self, collection_key: str) -> list[dict]:
        return await self._paged(f"collections/{collection_key}/items/top")

    async def children(self, item_key: str) -> list[dict]:
        return await self._json(f"items/{item_key}/children?limit=100")

    async def attachment_path(self, attachment_key: str) -> Path:
        response = await self._response(f"items/{attachment_key}/file/view/url")
        raw = response.text.strip()
        parsed = urlparse(raw)
        if parsed.scheme != "file":
            raise ZoteroUnavailable(f"Zotero 附件 {attachment_key} 不是本地文件")
        path = unquote(parsed.path)
        if re.match(r"^/[A-Za-z]:/", path):
            path = path[1:]
        local_path = Path(path)
        if not local_path.is_file():
            raise ZoteroUnavailable(f"Zotero 附件文件不存在：{local_path}")
        return local_path


def _create_or_update(
    session: Session,
    kb: KnowledgeBase,
    *,
    item_key: str,
    name: str,
    temporary: Path,
    digest: str,
    mime_type: str,
    folder_ids: list[str],
) -> tuple[str, IngestionJob | None]:
    source_uri = f"zotero://select/library/items/{item_key}"
    existing = session.scalar(
        select(Document).where(
            Document.knowledge_base_id == kb.id,
            Document.source_type == "zotero",
            Document.source_uri == source_uri,
        )
    )
    duplicate = session.scalar(
        select(Document).where(
            Document.knowledge_base_id == kb.id,
            Document.sha256 == digest,
            Document.id != (existing.id if existing else ""),
        )
    )
    if duplicate:
        temporary.unlink(missing_ok=True)
        add_memberships(session, [duplicate.id], folder_ids)
        session.commit()
        return "reclassified", None
    if existing and existing.sha256 == digest:
        existing.name = name
        add_memberships(session, [existing.id], folder_ids)
        missing_file = not Path(existing.stored_path).is_file()
        if missing_file:
            final_dir = settings.upload_dir / kb.id / existing.id
            shutil.rmtree(final_dir, ignore_errors=True)
            final_dir.mkdir(parents=True)
            final_path = final_dir / temporary.name
            shutil.move(temporary, final_path)
            existing.stored_path = str(final_path)
            existing.mime_type = mime_type
        if existing.status in {"failed", "deferred"} or missing_file or not existing.index_revision:
            existing.status = "queued"
            existing.error = None
            job = session.scalar(
                select(IngestionJob).where(
                    IngestionJob.document_id == existing.id,
                    IngestionJob.status.in_(["queued", "running"]),
                )
            )
            if not job:
                job = IngestionJob(knowledge_base_id=kb.id, document_id=existing.id)
                session.add(job)
            session.commit()
            if not missing_file:
                temporary.unlink(missing_ok=True)
            return "updated", job
        session.commit()
        temporary.unlink(missing_ok=True)
        return "unchanged", None

    document = existing or Document(
        knowledge_base_id=kb.id,
        name=name,
        source_type="zotero",
        source_uri=source_uri,
        stored_path="",
        sha256=digest,
        mime_type=mime_type,
    )
    if not existing:
        session.add(document)
        session.flush()
    final_dir = settings.upload_dir / kb.id / document.id
    if final_dir.exists():
        shutil.rmtree(final_dir)
    final_dir.mkdir(parents=True)
    final_path = final_dir / temporary.name
    shutil.move(temporary, final_path)
    document.name = name
    document.stored_path = str(final_path)
    document.sha256 = digest
    document.mime_type = mime_type
    document.status = "queued"
    document.error = None
    job = IngestionJob(knowledge_base_id=kb.id, document_id=document.id)
    session.add(job)
    add_memberships(session, [document.id], folder_ids)
    session.commit()
    return ("updated" if existing else "imported"), job


def _mirror_collection_folders(
    session: Session, kb: KnowledgeBase, collections: list[dict]
) -> dict[str, DocumentFolder]:
    root = system_folders(session, kb.id)["zotero"]
    by_key = {item.get("key") or item.get("data", {}).get("key"): item for item in collections}
    folders: dict[str, DocumentFolder] = {}

    def ensure(key: str) -> DocumentFolder:
        if key in folders:
            return folders[key]
        item = by_key[key]
        data = item.get("data", {})
        parent_key = data.get("parentCollection") or None
        parent = ensure(parent_key) if parent_key and parent_key in by_key else root
        folder = session.scalar(
            select(DocumentFolder).where(
                DocumentFolder.knowledge_base_id == kb.id,
                DocumentFolder.source_kind == "zotero",
                DocumentFolder.external_key == key,
            )
        )
        if not folder:
            folder = DocumentFolder(
                knowledge_base_id=kb.id,
                parent_id=parent.id,
                name=data.get("name") or key,
                source_kind="zotero",
                external_key=key,
            )
            session.add(folder)
            session.flush()
        else:
            folder.parent_id = parent.id
            folder.name = data.get("name") or key
        folders[key] = folder
        return folder

    for key in by_key:
        if key:
            ensure(key)
    return folders


async def list_zotero_collections() -> list[dict]:
    async with ZoteroClient() as zotero:
        collections = await zotero.collections()
    return [
        {
            "key": item.get("key") or item.get("data", {}).get("key"),
            "name": item.get("data", {}).get("name") or item.get("key"),
            "parent_key": item.get("data", {}).get("parentCollection") or None,
            "item_count": int(item.get("meta", {}).get("numItems") or 0),
        }
        for item in collections
    ]


async def sync_zotero_library(
    session: Session,
    kb: KnowledgeBase,
    collection_keys: list[str],
    include_unfiled: bool,
) -> dict:
    counts = {
        "total": 0,
        "imported": 0,
        "updated": 0,
        "unchanged": 0,
        "reclassified": 0,
        "skipped": 0,
    }
    job_ids: list[str] = []
    temp_dir = settings.upload_dir / kb.id / "zotero-sync"
    temp_dir.mkdir(parents=True, exist_ok=True)

    async with ZoteroClient() as zotero:
        collections = await zotero.collections()
        collection_folders = _mirror_collection_folders(session, kb, collections)
        unknown = set(collection_keys) - set(collection_folders)
        if unknown:
            raise ZoteroUnavailable(f"Zotero collection 不存在：{', '.join(sorted(unknown))}")
        items_by_key: dict[str, dict] = {}
        selected_collection_items: dict[str, set[str]] = {}
        for key in collection_keys:
            if is_zotero_canceled(str(kb.id)):
                clear_zotero_cancel(str(kb.id))
                raise ZoteroCanceled("Zotero 同步已被用户取消")
            collection_items = await zotero.collection_items(key)
            selected_collection_items[key] = set()
            for item in collection_items:
                item_key = item.get("key") or item.get("data", {}).get("key")
                if item_key:
                    items_by_key[item_key] = item
                    selected_collection_items[key].add(item_key)
        removed_documents: list[Document] = []
        for key, item_keys in selected_collection_items.items():
            folder = collection_folders[key]
            memberships = list(
                session.execute(
                    select(DocumentFolderMembership, Document)
                    .join(Document, Document.id == DocumentFolderMembership.document_id)
                    .where(
                        DocumentFolderMembership.folder_id == folder.id,
                        Document.source_type == "zotero",
                    )
                )
            )
            for membership, document in memberships:
                document_key = (document.source_uri or "").rsplit("/", 1)[-1]
                if document_key not in item_keys:
                    session.delete(membership)
                    removed_documents.append(document)
                    counts["reclassified"] += 1
        session.flush()
        for document in removed_documents:
            ensure_document_membership(session, document)
        session.commit()
        if include_unfiled:
            for item in await zotero.top_items():
                if not item.get("data", {}).get("collections"):
                    item_key = item.get("key") or item.get("data", {}).get("key")
                    if item_key:
                        items_by_key[item_key] = item
        items = list(items_by_key.values())
        for item in items:
            if is_zotero_canceled(str(kb.id)):
                clear_zotero_cancel(str(kb.id))
                raise ZoteroCanceled("Zotero 同步已被用户取消")
            data = item.get("data", {})
            item_type = data.get("itemType")
            if item_type in {"note", "annotation"}:
                continue
            item_key = item.get("key") or data.get("key")
            if not item_key:
                continue
            counts["total"] += 1
            children = [] if item_type == "attachment" else await zotero.children(item_key)
            pdf = (
                item
                if item_type == "attachment" and data.get("contentType") == "application/pdf"
                else next(
                    (
                        child
                        for child in children
                        if child.get("data", {}).get("itemType") == "attachment"
                        and child.get("data", {}).get("contentType") == "application/pdf"
                    ),
                    None,
                )
            )
            title = data.get("title") or item_key
            if pdf:
                source = await zotero.attachment_path(pdf.get("key") or pdf["data"]["key"])
                suffix = source.suffix or ".pdf"
                temporary = temp_dir / f"{item_key}-{_safe_name(title)}{suffix}"
                shutil.copy2(source, temporary)
                mime_type = pdf.get("data", {}).get("contentType") or "application/pdf"
                name = title + suffix
            else:
                temporary = temp_dir / f"{item_key}-{_safe_name(title)}.md"
                temporary.write_text(_metadata_markdown(item, children), encoding="utf-8")
                mime_type = "text/markdown"
                name = title + ".md"
            if temporary.stat().st_size > settings.max_upload_mb * 1024 * 1024:
                temporary.unlink(missing_ok=True)
                counts["skipped"] += 1
                continue
            digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
            item_collection_keys = data.get("collections") or []
            folder_ids = [
                collection_folders[key].id
                for key in item_collection_keys
                if key in collection_folders and (not collection_keys or key in collection_keys)
            ]
            if not folder_ids:
                folder_ids = [system_folders(session, kb.id)["zotero_unfiled"].id]
            status, job = _create_or_update(
                session,
                kb,
                item_key=item_key,
                name=name,
                temporary=temporary,
                digest=digest,
                mime_type=mime_type or mimetypes.guess_type(name)[0] or "application/octet-stream",
                folder_ids=folder_ids,
            )
            counts[status] += 1
            if job:
                job_ids.append(job.id)
    shutil.rmtree(temp_dir, ignore_errors=True)
    return {**counts, "job_ids": job_ids}
