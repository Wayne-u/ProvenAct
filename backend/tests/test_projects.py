import json
import os
from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.features.chat.runs.models import ConversationPermissionGrant, ConversationRun
from app.main import app
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Document, IngestionJob, Message
from app.runtime.tools.artifacts import persist_large_tool_output
from app.runtime.workspace.paths import Workspace, WorkspacePathError
from tests.api_client import authenticate


def test_workspace_rejects_broad_security_boundaries(tmp_path: Path):
    with pytest.raises(WorkspacePathError, match="根目录|主目录"):
        Workspace.open(str(Path.home()))
    with pytest.raises(WorkspacePathError, match="根目录|主目录"):
        Workspace.open(str(Path(tmp_path.anchor)))
    if os.name == "nt" and os.environ.get("SystemRoot"):
        with pytest.raises(WorkspacePathError, match="系统目录"):
            Workspace.open(os.environ["SystemRoot"])

    project = tmp_path / "ordinary-project"
    project.mkdir()
    assert Workspace.open(str(project)).root == project.resolve()


def test_project_lifecycle_preserves_local_directory(monkeypatch, tmp_path: Path):
    project_root = tmp_path / "source-project"
    project_root.mkdir()
    sentinel = project_root / "keep.txt"
    sentinel.write_text("local content", encoding="utf-8")
    sensitive_root = tmp_path / ".ssh"
    sensitive_root.mkdir()
    nested_sensitive_root = sensitive_root / "nested-project"
    nested_sensitive_root.mkdir()

    with TestClient(app) as client:
        assert client.get("/api/projects").status_code == 401
        authenticate(client)
        assert client.post(
            "/api/projects", json={"root_path": "relative/project"}
        ).status_code == 422
        assert client.post(
            "/api/projects", json={"root_path": r"\\server\share"}
        ).status_code == 422
        assert client.post(
            "/api/projects", json={"root_path": str(sensitive_root)}
        ).status_code == 422
        assert client.post(
            "/api/projects", json={"root_path": str(nested_sensitive_root)}
        ).status_code == 422
        created = client.post("/api/projects", json={"root_path": str(project_root)})
        assert created.status_code == 201
        project = created.json()
        project_id = project["id"]
        snapshot_store = (
            get_settings().workspace_snapshot_dir
            / f"{Workspace.open(str(project_root)).workspace_id}.git"
        )
        snapshot_store.mkdir(parents=True, exist_ok=True)
        (snapshot_store / "HEAD").write_text("snapshot", encoding="utf-8")
        assert project["name"] == "source-project"
        assert Path(project["root_path"]) == project_root.resolve()
        assert project["archived_at"] is None
        assert project["knowledge_bases"] == []
        revealed: list[Path] = []
        monkeypatch.setattr(
            "app.features.projects.router.reveal_in_file_manager",
            lambda path: revealed.append(path),
        )
        assert client.post(f"/api/projects/{project_id}/reveal").status_code == 204
        assert revealed == [project_root.resolve()]

        duplicate = client.post("/api/projects", json={"root_path": str(project_root / ".")})
        assert duplicate.status_code == 409
        assert duplicate.json()["detail"]["code"] == "project_exists"
        assert client.delete(f"/api/projects/{project_id}").status_code == 409

        renamed = client.patch(
            f"/api/projects/{project_id}",
            json={"name": "Renamed Project"},
        )
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "Renamed Project"

        archived = client.post(f"/api/projects/{project_id}/archive")
        assert archived.status_code == 200
        assert archived.json()["archived_at"] is not None
        assert all(item["id"] != project_id for item in client.get("/api/projects").json())
        assert any(
            item["id"] == project_id
            for item in client.get("/api/projects", params={"archived": True}).json()
        )
        duplicate = client.post("/api/projects", json={"root_path": str(project_root)})
        assert duplicate.status_code == 409
        assert duplicate.json()["detail"]["code"] == "project_archived"
        assert client.get(f"/api/projects/{project_id}/directories").status_code == 409
        assert client.put(
            f"/api/projects/{project_id}/knowledge-bases",
            json={"knowledge_base_ids": []},
        ).status_code == 409

        restored = client.post(f"/api/projects/{project_id}/restore")
        assert restored.status_code == 200
        assert restored.json()["archived_at"] is None
        assert client.post(f"/api/projects/{project_id}/archive").status_code == 200
        assert client.delete(f"/api/projects/{project_id}").status_code == 204

    assert sentinel.read_text(encoding="utf-8") == "local content"
    assert not snapshot_store.exists()


def test_project_restore_requires_original_directory(tmp_path: Path):
    project_root = tmp_path / "restorable"
    moved_root = tmp_path / "moved"
    project_root.mkdir()

    with TestClient(app) as client:
        authenticate(client)
        project_id = client.post(
            "/api/projects", json={"root_path": str(project_root)}
        ).json()["id"]
        assert client.post(f"/api/projects/{project_id}/archive").status_code == 200
        project_root.rename(moved_root)
        unavailable = client.post(f"/api/projects/{project_id}/restore")
        assert unavailable.status_code == 422
        assert unavailable.json()["detail"]["code"] == "invalid_project_root"
        moved_root.rename(project_root)
        assert client.post(f"/api/projects/{project_id}/restore").status_code == 200
        assert client.post(f"/api/projects/{project_id}/archive").status_code == 200
        assert client.delete(f"/api/projects/{project_id}").status_code == 204


def test_project_mount_replacement_and_relative_directory_browse(tmp_path: Path):
    project_root = tmp_path / "mounted-project"
    source = project_root / "source"
    nested = source / "nested"
    nested.mkdir(parents=True)
    (project_root / ".git").mkdir()
    (project_root / "README.md").write_text("not a directory", encoding="utf-8")

    with TestClient(app) as client:
        authenticate(client)
        project_id = client.post(
            "/api/projects", json={"root_path": str(project_root)}
        ).json()["id"]
        first = client.post(
            "/api/knowledge-bases", json={"name": "Project mount first"}
        ).json()
        second = client.post(
            "/api/knowledge-bases", json={"name": "Project mount second"}
        ).json()

        mounted = client.put(
            f"/api/projects/{project_id}/knowledge-bases",
            json={"knowledge_base_ids": [second["id"], first["id"]]},
        )
        assert mounted.status_code == 200
        assert [item["id"] for item in mounted.json()["knowledge_bases"]] == [
            first["id"],
            second["id"],
        ]

        missing = client.put(
            f"/api/projects/{project_id}/knowledge-bases",
            json={"knowledge_base_ids": [first["id"], "missing"]},
        )
        assert missing.status_code == 422
        listed = next(
            item for item in client.get("/api/projects").json() if item["id"] == project_id
        )
        assert {item["id"] for item in listed["knowledge_bases"]} == {
            first["id"],
            second["id"],
        }
        duplicate = client.put(
            f"/api/projects/{project_id}/knowledge-bases",
            json={"knowledge_base_ids": [first["id"], first["id"]]},
        )
        assert duplicate.status_code == 422

        root_listing = client.get(f"/api/projects/{project_id}/directories")
        assert root_listing.status_code == 200
        assert root_listing.json() == {
            "path": ".",
            "parent": None,
            "directories": [{"name": "source", "path": "source"}],
        }
        nested_listing = client.get(
            f"/api/projects/{project_id}/directories", params={"path": "source"}
        )
        assert nested_listing.json() == {
            "path": "source",
            "parent": ".",
            "directories": [{"name": "nested", "path": "source/nested"}],
        }
        assert client.get(
            f"/api/projects/{project_id}/directories", params={"path": "../outside"}
        ).status_code == 422
        assert client.get(
            f"/api/projects/{project_id}/directories", params={"path": str(project_root)}
        ).status_code == 422

        assert client.delete(f"/api/knowledge-bases/{first['id']}").status_code == 204
        listed = next(
            item for item in client.get("/api/projects").json() if item["id"] == project_id
        )
        assert [item["id"] for item in listed["knowledge_bases"]] == [second["id"]]

        assert client.post(f"/api/projects/{project_id}/archive").status_code == 200
        assert client.delete(f"/api/projects/{project_id}").status_code == 204
        assert client.delete(f"/api/knowledge-bases/{second['id']}").status_code == 204


def test_project_archive_and_delete_clean_chat_metadata_and_artifacts(tmp_path: Path):
    project_root = tmp_path / "chat-project"
    project_root.mkdir()
    sentinel = project_root / "source.py"
    sentinel.write_text("print('keep')", encoding="utf-8")

    with TestClient(app) as client:
        authenticate(client)
        project = client.post(
            "/api/projects", json={"root_path": str(project_root)}
        ).json()
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations", json={}
        ).json()
        run = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "检查项目"},
        ).json()["run"]
        assert client.post(f"/api/projects/{project['id']}/archive").status_code == 409
        assert client.post(f"/api/runs/{run['id']}/cancel").status_code == 200
        with SessionLocal() as session:
            session.add(
                ConversationPermissionGrant(
                    conversation_id=conversation["id"],
                    permission="shell",
                    pattern="python *",
                    policy_hash="a" * 64,
                )
            )
            session.commit()
        artifact = persist_large_tool_output(
            run["id"],
            "cleanup-test",
            {"content": "artifact" * 100},
            threshold_tokens=1,
        )
        artifact_path = get_settings().context_artifact_dir / artifact
        assert artifact_path.is_file()
        assert client.post(f"/api/projects/{project['id']}/archive").status_code == 200
        assert client.get(
            f"/api/conversations/{conversation['id']}/messages"
        ).status_code == 404
        assert client.get(f"/api/runs/{run['id']}").status_code == 404
        assert client.get(f"/api/runs/{run['id']}/events").status_code == 404
        assert client.get(f"/api/runs/{run['id']}/stream").status_code == 404
        assert client.post(f"/api/runs/{run['id']}/cancel").status_code == 404
        with SessionLocal() as session:
            assert session.query(ConversationPermissionGrant).count() == 0
        assert client.delete(f"/api/projects/{project['id']}").status_code == 204

    with SessionLocal() as session:
        assert session.get(Conversation, conversation["id"]) is None
        assert session.get(ConversationRun, run["id"]) is None
        assert session.query(ConversationPermissionGrant).count() == 0
    assert not artifact_path.exists()
    assert sentinel.read_text(encoding="utf-8") == "print('keep')"


def test_knowledge_base_delete_blocks_active_run_then_keeps_project_chat(tmp_path: Path):
    project_root = tmp_path / "mounted-chat-project"
    project_root.mkdir()
    with TestClient(app) as client:
        authenticate(client)
        project = client.post(
            "/api/projects", json={"root_path": str(project_root)}
        ).json()
        knowledge_base = client.post(
            "/api/knowledge-bases", json={"name": "mounted-delete-test"}
        ).json()
        client.put(
            f"/api/projects/{project['id']}/knowledge-bases",
            json={"knowledge_base_ids": [knowledge_base["id"]]},
        )
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations", json={}
        ).json()
        run = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "保留这段聊天"},
        ).json()["run"]
        assert client.delete(
            f"/api/knowledge-bases/{knowledge_base['id']}"
        ).status_code == 409
        client.post(f"/api/runs/{run['id']}/cancel")
        with SessionLocal() as session:
            ingestion = IngestionJob(
                knowledge_base_id=knowledge_base["id"], status="running"
            )
            session.add(ingestion)
            assistant = session.get(Message, run["assistant_message_id"])
            assistant.citations_json = json.dumps(
                [{
                    "source_type": "document",
                    "knowledge_base_id": knowledge_base["id"],
                    "knowledge_base_name": knowledge_base["name"],
                    "excerpt": "历史证据",
                }],
                ensure_ascii=False,
            )
            session.commit()
            ingestion_id = ingestion.id
        assert client.delete(
            f"/api/knowledge-bases/{knowledge_base['id']}"
        ).status_code == 409
        still_mounted = next(
            item for item in client.get("/api/projects").json()
            if item["id"] == project["id"]
        )
        assert [item["id"] for item in still_mounted["knowledge_bases"]] == [
            knowledge_base["id"]
        ]
        with SessionLocal() as session:
            ingestion = session.get(IngestionJob, ingestion_id)
            ingestion.status = "canceled"
            session.commit()
        assert client.delete(
            f"/api/knowledge-bases/{knowledge_base['id']}"
        ).status_code == 204
        messages = client.get(
            f"/api/conversations/{conversation['id']}/messages"
        ).json()
        citation = next(item for item in messages if item["role"] == "assistant")[
            "citations"
        ][0]
        assert citation["knowledge_base_name"] == knowledge_base["name"]
        assert citation["source_deleted"] is True
        listed = next(
            item for item in client.get("/api/projects").json()
            if item["id"] == project["id"]
        )
        assert listed["knowledge_bases"] == []


def test_knowledge_base_delete_ignores_corrupted_document_paths(tmp_path: Path):
    project_root = tmp_path / "protected-project"
    project_root.mkdir()
    source = project_root / "source.py"
    parsed = project_root / "parsed.json"
    source.write_text("print('keep')", encoding="utf-8")
    parsed.write_text('{"keep": true}', encoding="utf-8")

    with TestClient(app) as client:
        authenticate(client)
        project = client.post(
            "/api/projects", json={"root_path": str(project_root)}
        ).json()
        knowledge_base = client.post(
            "/api/knowledge-bases", json={"name": "corrupted-path-delete-test"}
        ).json()
        client.put(
            f"/api/projects/{project['id']}/knowledge-bases",
            json={"knowledge_base_ids": [knowledge_base["id"]]},
        )
        with SessionLocal() as session:
            document = Document(
                knowledge_base_id=knowledge_base["id"],
                name="corrupted.txt",
                source_type="file",
                stored_path=str(source),
                parsed_path=str(parsed),
                sha256="0" * 64,
            )
            session.add(document)
            session.commit()
            document_id = document.id

        settings = get_settings()
        upload_root = settings.upload_dir / knowledge_base["id"] / document_id
        artifact_root = settings.artifact_dir / knowledge_base["id"] / document_id
        upload_root.mkdir(parents=True)
        artifact_root.mkdir(parents=True)
        (upload_root / "managed.txt").write_text("remove", encoding="utf-8")
        (artifact_root / "managed.json").write_text("{}", encoding="utf-8")

        assert client.delete(
            f"/api/knowledge-bases/{knowledge_base['id']}"
        ).status_code == 204
        assert source.read_text(encoding="utf-8") == "print('keep')"
        assert parsed.read_text(encoding="utf-8") == '{"keep": true}'
        assert client.post(f"/api/projects/{project['id']}/archive").status_code == 200
        assert client.delete(f"/api/projects/{project['id']}").status_code == 204

    assert source.read_text(encoding="utf-8") == "print('keep')"
    assert parsed.read_text(encoding="utf-8") == '{"keep": true}'
    assert not upload_root.exists()
    assert not artifact_root.exists()
