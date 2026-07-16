from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app


TEST_PASSWORD = "TestAdminPassword!2026"


def authenticate(client: TestClient) -> None:
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": TEST_PASSWORD},
    )
    if response.status_code == 401:
        initial = dict(
            line.split("=", 1)
            for line in Path(get_settings().data_dir / "initial-admin.txt")
            .read_text(encoding="utf-8")
            .splitlines()
        )
        response = client.post("/api/auth/login", json=initial)
        if response.json()["must_change_password"]:
            client.headers["X-CSRF-Token"] = client.cookies["rag_csrf"]
            response = client.post(
                "/api/auth/change-password",
                json={
                    "current_password": initial["password"],
                    "new_password": TEST_PASSWORD,
                },
            )
    assert response.status_code == 200
    client.headers["X-CSRF-Token"] = client.cookies["rag_csrf"]


def test_project_lifecycle_preserves_local_directory(tmp_path: Path):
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
        assert project["name"] == "source-project"
        assert Path(project["root_path"]) == project_root.resolve()
        assert project["archived_at"] is None
        assert project["knowledge_bases"] == []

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
