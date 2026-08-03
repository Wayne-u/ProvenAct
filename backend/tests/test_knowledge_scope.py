from uuid import uuid4

import pytest

from app.features.tools.knowledge import KnowledgeScope, _document, knowledge_tools
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Document, DocumentFolder, KnowledgeBase
from app.runtime.tools.errors import ToolFailure


def _document_row(knowledge_base_id: str, folder_id: str, name: str) -> Document:
    return Document(
        knowledge_base_id=knowledge_base_id,
        primary_folder_id=folder_id,
        name=name,
        source_type="text",
        stored_path=f"{name}.txt",
        sha256=uuid4().hex * 2,
        status="succeeded",
    )


def test_bound_knowledge_scope_rejects_other_folders_and_knowledge_bases():
    init_database()
    with SessionLocal() as session:
        first_kb = KnowledgeBase(name=f"scope-first-{uuid4()}")
        second_kb = KnowledgeBase(name=f"scope-second-{uuid4()}")
        session.add_all([first_kb, second_kb])
        session.flush()
        allowed_folder = DocumentFolder(
            knowledge_base_id=first_kb.id, name="allowed"
        )
        other_folder = DocumentFolder(
            knowledge_base_id=first_kb.id, name="other"
        )
        foreign_folder = DocumentFolder(
            knowledge_base_id=second_kb.id, name="foreign"
        )
        session.add_all([allowed_folder, other_folder, foreign_folder])
        session.flush()
        allowed = _document_row(first_kb.id, allowed_folder.id, "allowed")
        outside_folder = _document_row(first_kb.id, other_folder.id, "outside")
        foreign = _document_row(second_kb.id, foreign_folder.id, "foreign")
        session.add_all([allowed, outside_folder, foreign])
        session.flush()

        scopes = (
            KnowledgeScope(
                first_kb.id,
                first_kb.name,
                (allowed_folder.id,),
                "profile",
            ),
        )

        assert _document(session, scopes, allowed.id)[0].id == allowed.id
        with pytest.raises(ToolFailure, match="检索范围"):
            _document(session, scopes, outside_folder.id)
        with pytest.raises(ToolFailure, match="运行范围"):
            _document(session, scopes, foreign.id)

        definitions = {
            item["function"]["name"]: item["function"]["parameters"]
            for item in (tool.definition() for tool in knowledge_tools(scopes))
        }
        assert "knowledge_base_id" in definitions["list_documents"]["required"]
        assert "knowledge_base_id" in definitions["search_knowledge_base"]["required"]
