import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.features.network.downloader import WebAccessError
from app.features.models.client import ModelClient
from app.features.rag.router import _assert_public_web_url
from app.main import app
from tests.api_client import authenticate, create_project


def test_web_url_allows_proxy_fake_dns_but_not_literal_fake_ip(monkeypatch):
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("198.18.0.93", 443))],
    )
    import asyncio

    asyncio.run(_assert_public_web_url("https://example.com"))
    with pytest.raises(WebAccessError):
        asyncio.run(_assert_public_web_url("https://198.18.0.93"))




def test_health_and_knowledge_base_crud():
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["app_version"] == "0.1.0"
        assert health.json()["api_protocol_version"] == 1
        assert health.json()["database"] is True
        assert health.json()["rag_state"] in {
            "disabled",
            "starting",
            "unavailable",
            "warming_embedding",
            "warming_reranker",
            "ready",
            "failed",
        }
        assert "embedding_ready" in health.json()
        assert "reranker_ready" in health.json()
        assert health.json()["rag_auto_start"] is False
        assert health.headers["x-content-type-options"] == "nosniff"
        content_security_policy = health.headers["content-security-policy"]
        assert "script-src 'self'" in content_security_policy
        assert "style-src 'self' 'unsafe-inline'" in content_security_policy
        assert "font-src 'self' data:" in content_security_policy
        assert "frame-ancestors 'none'" in content_security_policy
        assert client.get("/api/knowledge-bases").status_code == 401
        authenticate(client)
        csrf = client.headers.pop("X-CSRF-Token")
        assert client.post("/api/knowledge-bases", json={"name": "CSRF"}).status_code == 403
        client.headers["X-CSRF-Token"] = csrf

        enabled = client.put("/api/rag-runtime", json={"enabled": True})
        assert enabled.status_code == 200
        assert enabled.json()["enabled"] is True
        disabled = client.put("/api/rag-runtime", json={"enabled": False})
        assert disabled.status_code == 200
        assert disabled.json()["state"] == "disabled"

        created = client.post(
            "/api/knowledge-bases",
            json={"name": "测试知识库", "description": "测试"},
        )
        assert created.status_code == 201
        kb_id = created.json()["id"]
        listed = client.get("/api/knowledge-bases").json()
        assert any(item["id"] == kb_id for item in listed)
        blocked = client.post(
            f"/api/knowledge-bases/{kb_id}/sources/web",
            json={"url": "http://127.0.0.1:8000/api/health"},
        )
        assert blocked.status_code == 422
        assert client.delete(f"/api/knowledge-bases/{kb_id}").status_code == 204


def test_knowledge_base_can_be_created_without_embedding(monkeypatch):
    monkeypatch.setattr(
        "app.features.rag.knowledge_routes.default_embedding_profile",
        lambda _session: None,
    )
    with TestClient(app) as client:
        authenticate(client)
        created = client.post(
            "/api/knowledge-bases",
            json={"name": "无 Embedding 知识库"},
        )
        assert created.status_code == 201
        payload = created.json()
        assert payload["embedding_profile_id"] is None
        assert payload["retrieval_available"] is False
        assert payload["retrieval_unavailable_reason"] == "rag_disabled"
        assert client.delete(f"/api/knowledge-bases/{payload['id']}").status_code == 204












def test_evaluation_case_json_and_csv_exchange():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "评测导入导出测试"}).json()
        dataset = client.post(
            "/api/evaluations/datasets",
            json={"knowledge_base_id": kb["id"], "name": "混合资料基线"},
        ).json()
        payload = [
            {
                "question": "操作手册如何启动服务？",
                "reference_answer": "运行启动脚本。",
                "answerable": True,
                "expected_document_ids": ["doc-manual"],
                "tags": ["manual"],
                "status": "approved",
            }
        ]
        imported = client.post(
            f"/api/evaluations/datasets/{dataset['id']}/cases/import",
            files={
                "file": (
                    "cases.json",
                    json.dumps(payload, ensure_ascii=False).encode(),
                    "application/json",
                )
            },
        )
        assert imported.json()["imported"] == 1
        cases = client.get(f"/api/evaluations/datasets/{dataset['id']}/cases").json()
        assert cases[0]["tags"] == ["manual"]
        reviewed = client.patch(
            f"/api/evaluations/cases/{cases[0]['id']}", json={"status": "draft"}
        )
        assert reviewed.json()["status"] == "draft"
        exported_json = client.get(
            f"/api/evaluations/datasets/{dataset['id']}/cases/export?format=json"
        )
        assert exported_json.json()[0]["question"] == payload[0]["question"]
        exported_csv = client.get(
            f"/api/evaluations/datasets/{dataset['id']}/cases/export?format=csv"
        )
        assert "expected_document_ids" in exported_csv.text
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204


def test_model_profile_can_be_edited_and_keeps_provider_contract(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        created = client.post(
            "/api/model-profiles",
            json={
                "name": "DeepSeek editable",
                "kind": "chat",
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-v4-flash",
                "api_key": "sk-test-key",
            },
        )
        assert created.status_code == 201
        profile = created.json()
        assert profile["base_url"] == "https://api.deepseek.com"
        assert profile["context_window"] == 200000
        assert profile["has_api_key"] is True
        assert profile["is_enabled"] is True
        updated = client.patch(
            f"/api/model-profiles/{profile['id']}",
            json={"name": "DeepSeek updated", "api_key": "sk-replaced-key"},
        )
        assert updated.status_code == 200
        assert updated.json()["name"] == "DeepSeek updated"
        disabled = client.patch(
            f"/api/model-profiles/{profile['id']}", json={"is_enabled": False}
        )
        assert disabled.json()["is_enabled"] is False
        assert client.post(f"/api/model-profiles/{profile['id']}/default").status_code == 409
        kb = client.post(
            "/api/knowledge-bases", json={"name": f"禁用模型测试-{profile['id']}"}
        ).json()
        project = create_project(client, tmp_path / "disabled-profile-project")
        rejected = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={"chat_profile_id": profile["id"]},
        )
        assert rejected.status_code == 422
        assert client.patch(
            f"/api/model-profiles/{profile['id']}", json={"is_enabled": True}
        ).status_code == 200
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204
        assert client.delete(f"/api/model-profiles/{profile['id']}").status_code == 204

        go = client.post(
            "/api/model-profiles",
            json={
                "name": "OpenCode Go",
                "kind": "chat",
                "provider": "opencode_go",
                "base_url": "https://wrong.example/v1",
                "model": "deepseek-v4-flash",
                "api_key": "go-test-key",
            },
        )
        assert go.status_code == 201
        assert go.json()["base_url"] == "https://opencode.ai/zen/go/v1"
        assert go.json()["context_window"] == 200000
        assert go.json()["max_output_tokens"] == 32000
        assert client.delete(f"/api/model-profiles/{go.json()['id']}").status_code == 204

        local = client.post(
            "/api/model-profiles",
            json={
                "name": "Local disabled",
                "kind": "chat",
                "provider": "ollama",
                "base_url": "http://localhost:11434/v1",
                "model": "qwen-test",
            },
        )
        assert local.status_code == 201
        assert local.json()["is_enabled"] is False
        assert local.json()["context_window"] == 200000
        assert local.json()["max_output_tokens"] == 32000
        assert client.patch(
            f"/api/model-profiles/{local.json()['id']}",
            json={"context_window": None},
        ).status_code == 422
        assert client.delete(f"/api/model-profiles/{local.json()['id']}").status_code == 204


def test_embedding_profile_connection_test_keeps_model_resident(monkeypatch):
    unload_flags: list[bool] = []

    async def fake_embeddings(_client, _texts, *, unload_local=True):
        unload_flags.append(unload_local)
        return [[1.0, 0.0, 0.0]]

    monkeypatch.setattr(ModelClient, "embeddings", fake_embeddings)
    with TestClient(app) as client:
        authenticate(client)
        profile = next(
            item
            for item in client.get("/api/model-profiles").json()
            if item["kind"] == "embedding"
        )
        response = client.post(f"/api/model-profiles/{profile['id']}/test")

    assert response.status_code == 200
    assert response.json()["dimensions"] == 3
    assert unload_flags == [False]


def test_chat_profile_connection_test_validates_configured_output_limit(monkeypatch):
    requested: list[int] = []

    async def fake_complete(_client, _messages, **kwargs):
        requested.append(kwargs["max_tokens"])
        return "OK"

    async def fake_tool_decision(_client, *_args, **_kwargs):
        return {
            "tool_calls": [
                {"id": "echo", "function": {"name": "echo", "arguments": "{}"}}
            ]
        }

    monkeypatch.setattr(ModelClient, "complete", fake_complete)
    monkeypatch.setattr(ModelClient, "tool_decision", fake_tool_decision)
    with TestClient(app) as client:
        authenticate(client)
        profile = next(
            item
            for item in client.get("/api/model-profiles").json()
            if item["kind"] == "chat" and item["is_enabled"]
        )
        response = client.post(f"/api/model-profiles/{profile['id']}/test")

    assert response.status_code == 200
    assert requested == [profile["max_output_tokens"]]
