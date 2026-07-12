from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.main import app
from app.config import get_settings
from app.database import SessionLocal
from app.features.agent.models import AgentTask, AgentToolExecution
from app.features.rag.router import _assert_public_web_url


TEST_PASSWORD = "TestAdminPassword!2026"


def test_web_url_allows_proxy_fake_dns_but_not_literal_fake_ip(monkeypatch):
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("198.18.0.93", 443))],
    )
    import asyncio

    asyncio.run(_assert_public_web_url("https://example.com"))
    with pytest.raises(HTTPException):
        asyncio.run(_assert_public_web_url("https://198.18.0.93"))


def authenticate(client: TestClient) -> None:
    response = client.post("/api/auth/login", json={"username": "admin", "password": TEST_PASSWORD})
    if response.status_code == 401:
        initial = dict(
            line.split("=", 1)
            for line in Path(get_settings().data_dir / "initial-admin.txt")
            .read_text(encoding="utf-8")
            .splitlines()
        )
        response = client.post("/api/auth/login", json=initial)
    assert response.status_code == 200
    client.headers["X-CSRF-Token"] = client.cookies["rag_csrf"]
    if response.json()["must_change_password"]:
        changed = client.post(
            "/api/auth/change-password",
            json={"current_password": initial["password"], "new_password": TEST_PASSWORD},
        )
        assert changed.status_code == 200


def test_health_and_knowledge_base_crud():
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["database"] is True
        assert health.headers["x-content-type-options"] == "nosniff"
        assert "frame-ancestors 'none'" in health.headers["content-security-policy"]
        assert client.get("/api/knowledge-bases").status_code == 401
        authenticate(client)
        csrf = client.headers.pop("X-CSRF-Token")
        assert client.post("/api/knowledge-bases", json={"name": "CSRF"}).status_code == 403
        client.headers["X-CSRF-Token"] = csrf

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


def test_conversation_management():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "会话测试库"}).json()
        created = client.post(
            "/api/conversations",
            json={"knowledge_base_id": kb["id"], "title": "新对话"},
        )
        assert created.status_code == 201
        conversation = created.json()
        assert conversation["chat_profile_id"]
        updated = client.patch(
            f"/api/conversations/{conversation['id']}",
            json={
                "title": "手动命名",
                "thinking_enabled": True,
                "thinking_effort": "high",
            },
        ).json()
        assert updated["title"] == "手动命名"
        assert updated["thinking_enabled"] is True
        assert updated["thinking_effort"] == "high"
        assert client.delete(f"/api/conversations/{conversation['id']}/messages").status_code == 204
        assert client.delete(f"/api/conversations/{conversation['id']}").status_code == 204
        assert client.get(f"/api/conversations/{conversation['id']}/messages").status_code == 404
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204


def test_model_profile_can_be_edited_and_keeps_provider_contract():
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
        assert profile["has_api_key"] is True
        updated = client.patch(
            f"/api/model-profiles/{profile['id']}",
            json={"name": "DeepSeek updated", "api_key": "sk-replaced-key"},
        )
        assert updated.status_code == 200
        assert updated.json()["name"] == "DeepSeek updated"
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
        assert client.delete(f"/api/model-profiles/{go.json()['id']}").status_code == 204


def test_agent_task_management():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "Agent 测试库"}).json()
        created = client.post(
            "/api/agent/tasks",
            json={"knowledge_base_id": kb["id"], "objective": "整理测试知识库中的主要观点"},
        )
        assert created.status_code == 201
        task = created.json()
        paused = client.post(f"/api/agent/tasks/{task['id']}/pause")
        assert paused.status_code == 200
        assert paused.json()["status"] == "paused"
        events = client.get(f"/api/agent/tasks/{task['id']}/events").json()
        assert events[0]["event_type"] == "status"
        resumed = client.post(f"/api/agent/tasks/{task['id']}/resume")
        assert resumed.json()["status"] == "queued"
        canceled = client.post(f"/api/agent/tasks/{task['id']}/cancel")
        assert canceled.json()["status"] == "canceled"
        assert client.delete(f"/api/agent/tasks/{task['id']}").status_code == 204
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204


def test_regenerate_agent_report_resets_research_state():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "Agent 重生成测试库"}).json()
        task = client.post(
            "/api/agent/tasks",
            json={"knowledge_base_id": kb["id"], "objective": "重新研究测试资料中的主要结论"},
        ).json()
        with SessionLocal() as session:
            stored = session.get(AgentTask, task["id"])
            stored.status = "succeeded"
            stored.tool_calls_used = 10
            stored.step_count = 8
            stored.plan_json = '["旧计划一", "旧计划二", "旧计划三"]'
            stored.messages_json = '[{"role":"user","content":"旧上下文"}]'
            stored.evidence_json = '[{"document_id":"doc-old"}]'
            stored.report_markdown = "旧报告"
            session.add(
                AgentToolExecution(
                    task_id=stored.id,
                    sequence=1,
                    tool_name="list_documents",
                    arguments_json="{}",
                )
            )
            session.commit()

        regenerated = client.post(f"/api/agent/tasks/{task['id']}/regenerate-report")
        assert regenerated.status_code == 200
        body = regenerated.json()
        assert body["tool_calls_used"] == 0
        assert body["step_count"] == 0
        assert body["plan"] == []
        assert body["report_markdown"] == ""
        events = client.get(f"/api/agent/tasks/{task['id']}/events").json()
        assert len(events) == 1
        with SessionLocal() as session:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(AgentToolExecution)
                    .where(AgentToolExecution.task_id == task["id"])
                )
                == 0
            )

        client.post(f"/api/agent/tasks/{task['id']}/cancel")
        assert client.delete(f"/api/agent/tasks/{task['id']}").status_code == 204
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204
