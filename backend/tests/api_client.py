import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import get_settings

TEST_PASSWORD = "TestAdminPassword!2026"


def authenticate(client: TestClient) -> None:
    current_password = TEST_PASSWORD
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
        current_password = initial["password"]
    assert response.status_code == 200
    client.headers["X-CSRF-Token"] = client.cookies["rag_csrf"]
    if response.json()["must_change_password"]:
        changed = client.post(
            "/api/auth/change-password",
            json={
                "current_password": current_password,
                "new_password": TEST_PASSWORD,
            },
        )
        assert changed.status_code == 200


def create_project(client: TestClient, root: Path) -> dict:
    root.mkdir(exist_ok=True)
    response = client.post("/api/projects", json={"root_path": str(root)})
    assert response.status_code == 201
    return response.json()


def post_run(
    client: TestClient,
    conversation_id: str,
    payload: dict,
    *,
    files: list[tuple[str, tuple[str, bytes, str]]] | None = None,
):
    return client.post(
        f"/api/conversations/{conversation_id}/runs",
        data={"payload": json.dumps(payload, ensure_ascii=False)},
        files=files or [],
    )
