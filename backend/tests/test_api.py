from fastapi.testclient import TestClient

from app.main import app


def test_health_and_knowledge_base_crud():
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["database"] is True

        created = client.post(
            "/api/knowledge-bases",
            json={"name": "测试知识库", "description": "测试"},
        )
        assert created.status_code == 201
        kb_id = created.json()["id"]
        listed = client.get("/api/knowledge-bases").json()
        assert any(item["id"] == kb_id for item in listed)
        assert client.delete(f"/api/knowledge-bases/{kb_id}").status_code == 204

