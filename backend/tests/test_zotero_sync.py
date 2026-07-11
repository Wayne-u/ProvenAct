import pytest
from sqlalchemy import select

from app.database import SessionLocal, init_database
from app.models import Document, KnowledgeBase, ModelProfile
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

        first = await sync_zotero_library(session, kb)
        assert first["imported"] == 1
        assert len(first["job_ids"]) == 1
        document = session.scalar(
            select(Document).where(Document.knowledge_base_id == kb.id)
        )
        document_id = document.id
        assert document.source_type == "zotero"
        assert "第一版摘要" in open(document.stored_path, encoding="utf-8").read()

        second = await sync_zotero_library(session, kb)
        assert second["unchanged"] == 1

        FakeZotero.abstract = "更新后的摘要"
        third = await sync_zotero_library(session, kb)
        assert third["updated"] == 1
        updated = session.scalar(
            select(Document).where(Document.knowledge_base_id == kb.id)
        )
        assert updated.id == document_id
        assert "更新后的摘要" in open(updated.stored_path, encoding="utf-8").read()
