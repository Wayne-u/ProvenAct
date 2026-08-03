from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select

from app.features.chat.api.schemas import (
    KnowledgeBaseReference,
    KnowledgeFolderReference,
    WorkspacePathReference,
)
from app.features.chat.scope import (
    RunScopeSnapshot,
    ScopeError,
    reference_snapshots,
    resolve_run_scope,
    validate_persisted_scope,
)
from app.features.projects.models import Project, ProjectKnowledgeBase
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import DocumentFolder, KnowledgeBase, ModelProfile
from app.features.rag.runtime import rag_runtime
from app.runtime.workspace.paths import Workspace


def test_scope_resolver_handles_multi_kb_focus_and_strict_snapshots(
    monkeypatch, tmp_path
):
    init_database()
    source = tmp_path / "source"
    source.mkdir()
    workspace = Workspace.open(str(tmp_path))
    with SessionLocal() as session:
        embedding = session.scalar(
            select(ModelProfile).where(ModelProfile.kind == "embedding")
        )
        first = KnowledgeBase(
            name=f"scope-first-{uuid4()}", embedding_profile_id=embedding.id
        )
        second = KnowledgeBase(
            name=f"scope-second-{uuid4()}", embedding_profile_id=embedding.id
        )
        project = Project(
            name="scope-project",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([first, second, project])
        session.flush()
        folder = DocumentFolder(knowledge_base_id=first.id, name="parent")
        session.add(folder)
        session.flush()
        child = DocumentFolder(
            knowledge_base_id=first.id,
            parent_id=folder.id,
            name="child",
        )
        session.add(child)
        session.add_all(
            [
                ProjectKnowledgeBase(project_id=project.id, knowledge_base_id=first.id),
                ProjectKnowledgeBase(project_id=project.id, knowledge_base_id=second.id),
            ]
        )
        session.flush()
        monkeypatch.setattr(rag_runtime, "_state", "ready")
        folder_only = resolve_run_scope(
            session,
            project.id,
            [
                KnowledgeFolderReference(
                    kind="knowledge_folder",
                    knowledge_base_id=first.id,
                    folder_id=child.id,
                )
            ],
        ).snapshot
        assert folder_only.model_dump()["knowledge_bases"][0]["folders"] == [
            {"folder_id": child.id, "display_path": "parent/child"}
        ]
        assert reference_snapshots(folder_only) == [
            {
                "kind": "knowledge_folder",
                "knowledge_base_id": first.id,
                "knowledge_base_name": first.name,
                "folder_id": child.id,
                "folder_path": "parent/child",
            }
        ]
        resolved = resolve_run_scope(
            session,
            project.id,
            [
                KnowledgeFolderReference(
                    kind="knowledge_folder",
                    knowledge_base_id=first.id,
                    folder_id=child.id,
                ),
                KnowledgeBaseReference(
                    kind="knowledge_base", knowledge_base_id=first.id
                ),
                KnowledgeBaseReference(
                    kind="knowledge_base", knowledge_base_id=second.id
                ),
                WorkspacePathReference(kind="workspace_path", path="source"),
            ],
        )
        snapshot = resolved.snapshot
        assert snapshot.workspace_paths == ["source"]
        assert snapshot.knowledge_explicit is True
        assert [item.knowledge_base_id for item in snapshot.knowledge_bases] == [
            first.id,
            second.id,
        ]
        assert snapshot.knowledge_bases[0].folder_ids == []
        assert snapshot.warnings == []
        validate_persisted_scope(
            session, project.id, snapshot, str(workspace.root)
        )
        source.rmdir()
        with pytest.raises(ScopeError, match="关注路径已失效"):
            validate_persisted_scope(
                session, project.id, snapshot, str(workspace.root)
            )
        source.mkdir()

        session.execute(
            delete(ProjectKnowledgeBase).where(
                ProjectKnowledgeBase.project_id == project.id,
                ProjectKnowledgeBase.knowledge_base_id == first.id,
            )
        )
        with pytest.raises(ScopeError, match="授权已撤销"):
            validate_persisted_scope(
                session, project.id, snapshot, str(workspace.root)
            )

    with pytest.raises(ValidationError):
        RunScopeSnapshot.model_validate(
            {"version": 1, "workspace_paths": [], "extra": True}
        )


@pytest.mark.parametrize("rag_state", ["failed", "warming_reranker"])
def test_scope_resolver_warns_for_default_unavailable_but_rejects_explicit(
    monkeypatch, tmp_path, rag_state
):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    with SessionLocal() as session:
        embedding = session.scalar(
            select(ModelProfile).where(ModelProfile.kind == "embedding")
        )
        knowledge_base = KnowledgeBase(
            name=f"unavailable-{uuid4()}", embedding_profile_id=embedding.id
        )
        project = Project(
            name="unavailable-project",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([knowledge_base, project])
        session.flush()
        session.add(
            ProjectKnowledgeBase(
                project_id=project.id,
                knowledge_base_id=knowledge_base.id,
            )
        )
        session.flush()
        monkeypatch.setattr(rag_runtime, "_state", rag_state)
        default = resolve_run_scope(session, project.id, [])
        assert default.snapshot.knowledge_bases == []
        assert knowledge_base.name in default.snapshot.warnings[0]
        with pytest.raises(ScopeError, match="当前不可检索"):
            resolve_run_scope(
                session,
                project.id,
                [
                    KnowledgeBaseReference(
                        kind="knowledge_base",
                        knowledge_base_id=knowledge_base.id,
                    )
                ],
            )
        with pytest.raises(ScopeError, match="路径"):
            resolve_run_scope(
                session,
                project.id,
                [WorkspacePathReference(kind="workspace_path", path="missing")],
            )
