import pytest
from sqlalchemy import select

from app.database import SessionLocal, init_database
from app.models import (
    Document,
    DocumentFolder,
    DocumentFolderMembership,
    KnowledgeBase,
    ModelProfile,
)
from app.zotero_sync import sync_zotero_library


class FakeZotero:
    abstract = "第一版摘要"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        pass

    async def top_items(self):
        return [
            {
                "key": "ABCD1234",
                "data": {
                    "itemType": "journalArticle",
                    "title": "测试文献",
                    "abstractNote": self.abstract,
                    "creators": [{"firstName": "三", "lastName": "张"}],
                },
            }
        ]

    async def children(self, _item_key):
        return []

    async def collections(self):
        return []


class FakeCollectionZotero(FakeZotero):
    include_item = True

    async def collections(self):
        return [{"key": "COLL1", "data": {"name": "同步协议"}}]

    async def collection_items(self, _collection_key):
        if not self.include_item:
            return []
        items = await self.top_items()
        items[0]["data"]["collections"] = ["COLL1"]
        return items


@pytest.mark.asyncio
async def test_zotero_sync_imports_and_updates(monkeypatch):
    init_database()
    monkeypatch.setattr("app.zotero_sync.ZoteroClient", FakeZotero)
    with SessionLocal() as session:
        profile = session.scalar(select(ModelProfile).where(ModelProfile.kind == "embedding"))
        kb = KnowledgeBase(
            name="Zotero 同步测试",
            embedding_profile_id=profile.id,
            evidence_threshold=0.35,
        )
        session.add(kb)
        session.commit()

        first = await sync_zotero_library(session, kb, [], True)
        assert first["imported"] == 1
        assert len(first["job_ids"]) == 1
        document = session.scalar(select(Document).where(Document.knowledge_base_id == kb.id))
        document_id = document.id
        assert document.source_type == "zotero"
        assert "第一版摘要" in open(document.stored_path, encoding="utf-8").read()
        document.status = "succeeded"
        document.index_revision = "v2-test"
        session.commit()

        second = await sync_zotero_library(session, kb, [], True)
        assert second["unchanged"] == 1

        FakeZotero.abstract = "更新后的摘要"
        third = await sync_zotero_library(session, kb, [], True)
        assert third["updated"] == 1
        updated = session.scalar(select(Document).where(Document.knowledge_base_id == kb.id))
        assert updated.id == document_id
        assert "更新后的摘要" in open(updated.stored_path, encoding="utf-8").read()


@pytest.mark.asyncio
async def test_zotero_selected_collection_removes_stale_membership(monkeypatch):
    init_database()
    FakeCollectionZotero.include_item = True
    monkeypatch.setattr("app.zotero_sync.ZoteroClient", FakeCollectionZotero)
    with SessionLocal() as session:
        profile = session.scalar(select(ModelProfile).where(ModelProfile.kind == "embedding"))
        kb = KnowledgeBase(name="Zotero 归类测试", embedding_profile_id=profile.id)
        session.add(kb)
        session.commit()

        first = await sync_zotero_library(session, kb, ["COLL1"], False)
        assert first["imported"] == 1
        collection = session.scalar(
            select(DocumentFolder).where(DocumentFolder.external_key == "COLL1")
        )
        document = session.scalar(select(Document).where(Document.knowledge_base_id == kb.id))
        assert session.scalar(
            select(DocumentFolderMembership).where(
                DocumentFolderMembership.document_id == document.id,
                DocumentFolderMembership.folder_id == collection.id,
            )
        )

        FakeCollectionZotero.include_item = False
        second = await sync_zotero_library(session, kb, ["COLL1"], False)
        assert second["reclassified"] == 1
        memberships = list(
            session.scalars(
                select(DocumentFolderMembership).where(
                    DocumentFolderMembership.document_id == document.id
                )
            )
        )
        assert len(memberships) == 1
        assert memberships[0].folder_id != collection.id
