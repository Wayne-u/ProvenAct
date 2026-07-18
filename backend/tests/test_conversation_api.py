import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.features.chat.models import ConversationRun
from app.main import app
from app.persistence.database import SessionLocal
from app.persistence.models import EMPTY_CONVERSATION_MEMORY, Conversation
from app.runtime.rag_runtime import rag_runtime
from tests.api_client import authenticate, create_project


def test_conversation_management(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "conversation-project")
        kb = client.post("/api/knowledge-bases", json={"name": "会话测试库"}).json()
        client.put(
            f"/api/projects/{project['id']}/knowledge-bases",
            json={"knowledge_base_ids": [kb["id"]]},
        )
        created = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={"title": "新对话"},
        )
        assert created.status_code == 201
        conversation = created.json()
        assert conversation["chat_profile_id"]
        preview = client.post(
            f"/api/projects/{project['id']}/context-preview",
            json={
                "profile_id": conversation["chat_profile_id"],
                "conversation_id": conversation["id"],
                "mode": "chat",
                "thinking_effort": "off",
            },
        )
        assert preview.status_code == 200
        budget = preview.json()
        assert budget["context_window"] > budget["input_limit"]
        assert budget["available_tokens"] <= budget["input_limit"]
        assert budget["tool_current_tokens"] == 0
        assert "goals" not in budget
        deep_preview = client.post(
            f"/api/projects/{project['id']}/context-preview",
            json={
                "profile_id": conversation["chat_profile_id"],
                "conversation_id": conversation["id"],
                "mode": "deep_research",
            },
        ).json()
        assert deep_preview["tool_schema_tokens"] > 0
        assert deep_preview["system_tokens"] > 0
        assert deep_preview["available_tokens"] < deep_preview["input_limit"]
        assert deep_preview["memory_tokens"] == 0
        assert deep_preview["history_tokens"] == 0
        assert deep_preview["tool_min_tokens"] > 0
        invalid_scope = client.post(
            f"/api/projects/{project['id']}/context-preview",
            json={
                "profile_id": conversation["chat_profile_id"],
                "references": [
                    {
                        "kind": "knowledge_folder",
                        "knowledge_base_id": kb["id"],
                        "folder_id": "not-this-kb",
                    }
                ],
            },
        )
        assert invalid_scope.status_code == 422
        compact = client.post(f"/api/conversations/{conversation['id']}/compact")
        assert compact.status_code == 200
        assert compact.json() == {"status": "not_needed", "boundary_message_id": None}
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
        accepted = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "敏感上下文", "mode": "chat"},
        )
        assert accepted.status_code == 202
        run_id = accepted.json()["run"]["id"]
        user_message_id = accepted.json()["user_message_id"]
        assert accepted.json()["run"]["max_tool_calls"] == 64
        assert accepted.json()["run"]["cached_input_tokens"] == 0
        assert accepted.json()["run"]["model_calls"] == 0
        assert accepted.json()["run"]["peak_input_tokens"] == 0
        with SessionLocal() as session:
            stored = session.get(Conversation, conversation["id"])
            stored.memory_json = json.dumps(
                {
                    "version": 2,
                    "goals": [
                        {
                            "text": "完成上下文改造",
                            "source_message_id": user_message_id,
                        }
                    ],
                    "preferences": [],
                    "constraints": [],
                    "decisions": [],
                    "facts": [],
                    "entities": [],
                    "open_items": [],
                    "outcomes": [],
                },
                ensure_ascii=False,
            )
            session.commit()
        memory = client.get(f"/api/conversations/{conversation['id']}/memory")
        assert memory.status_code == 200
        goal = memory.json()["goals"][0]
        assert goal["text"] == "完成上下文改造"
        assert goal["source_message_id"] == user_message_id
        assert goal["source_role"] == "user"
        assert goal["source_created_at"]
        assert 4_096 <= memory.json()["token_limit"] <= 8_192
        messages = client.get(f"/api/conversations/{conversation['id']}/messages").json()
        assistant = next(item for item in messages if item["role"] == "assistant")
        assert assistant["run_id"] == run_id
        assert assistant["run_mode"] == "chat"
        assert assistant["run_status"] == "queued"
        assert assistant["report_summary"] == ""
        with SessionLocal() as session:
            pending_run = session.get(ConversationRun, run_id)
            pending_run.status = "awaiting_approval"
            pending_run.stage = "awaiting_approval"
            session.commit()
        assert client.delete(f"/api/conversations/{conversation['id']}/messages").status_code == 409
        assert client.post(f"/api/conversations/{conversation['id']}/compact").status_code == 409
        assert client.post(f"/api/runs/{run_id}/cancel").json()["status"] == "canceled"
        assert (
            client.post(f"/api/conversations/{conversation['id']}/retrieval-scope/reset").status_code
            == 405
        )
        with SessionLocal() as session:
            session.get(Conversation, conversation["id"]).memory_json = "corrupt"
            session.commit()
        assert client.delete(f"/api/conversations/{conversation['id']}/messages").status_code == 204
        assert client.get(f"/api/conversations/{conversation['id']}/messages").json() == []
        with SessionLocal() as session:
            saved = session.get(Conversation, conversation["id"])
            assert saved.memory_json == EMPTY_CONVERSATION_MEMORY
            assert saved.memory_until_message_id is None
            assert session.get(ConversationRun, run_id) is None
        assert client.delete(f"/api/conversations/{conversation['id']}").status_code == 204
        assert client.get(f"/api/conversations/{conversation['id']}/messages").status_code == 404
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204


def test_retrieval_folder_scope_applies_only_to_the_current_run(
    monkeypatch, tmp_path: Path
):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "folder-scope-project")
        kb = client.post("/api/knowledge-bases", json={"name": "单轮范围测试库"}).json()
        client.put(
            f"/api/projects/{project['id']}/knowledge-bases",
            json={"knowledge_base_ids": [kb["id"]]},
        )
        monkeypatch.setattr(rag_runtime, "_state", "ready")
        folder = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "限定资料"},
        ).json()
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()

        first = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={
                "content": "只查这个文件夹",
                "references": [
                    {
                        "kind": "knowledge_folder",
                        "knowledge_base_id": kb["id"],
                        "folder_id": folder["id"],
                    }
                ],
            },
        ).json()["run"]
        assert first["scope"]["knowledge_bases"][0]["folders"] == [
            {"folder_id": folder["id"], "display_path": "限定资料"}
        ]
        client.post(f"/api/runs/{first['id']}/cancel")

        second = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "下一轮不限定范围"},
        ).json()["run"]
        assert second["scope"]["knowledge_bases"][0]["folders"] == []
        client.post(f"/api/runs/{second['id']}/cancel")

        client.put(
            f"/api/projects/{project['id']}/knowledge-bases",
            json={"knowledge_base_ids": []},
        )
        messages = client.get(f"/api/conversations/{conversation['id']}/messages").json()
        user_messages = [item for item in messages if item["role"] == "user"]
        assert user_messages[0]["references"][0] == {
            "kind": "knowledge_folder",
            "knowledge_base_id": kb["id"],
            "knowledge_base_name": "单轮范围测试库",
            "folder_id": folder["id"],
            "folder_path": "限定资料",
            "source_deleted": False,
            "folder_deleted": False,
        }
        assert user_messages[1]["references"] == []


def test_current_message_over_profile_input_limit_returns_422(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "input-limit-project")
        profile = client.post(
            "/api/model-profiles",
            json={
                "name": "小窗口边界测试",
                "kind": "chat",
                "provider": "openai_compatible",
                "base_url": "https://example.test/v1",
                "model": "small-context-test",
                "context_window": 4096,
                "max_output_tokens": 512,
            },
        ).json()
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={"chat_profile_id": profile["id"]},
        ).json()

        response = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "问" * 100_000},
        )
        assert response.status_code == 422
        assert response.json()["detail"]["message"] == "当前消息超过模型输入上限"
        assert client.get(f"/api/conversations/{conversation['id']}/messages").json() == []


def test_deep_scope_fixed_context_overflow_returns_422(monkeypatch, tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "deep-scope-limit-project")
        profile = client.post(
            "/api/model-profiles",
            json={
                "name": "研究范围边界测试",
                "kind": "chat",
                "provider": "openai_compatible",
                "base_url": "https://example.test/v1",
                "model": "scope-context-test",
                "context_window": 16_000,
                "max_output_tokens": 2_000,
            },
        ).json()
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={"chat_profile_id": profile["id"]},
        ).json()
        oversized_scope = "scope " * 20_000
        monkeypatch.setattr(
            "app.features.chat.conversation_routes.scope_instruction",
            lambda _scope: oversized_scope,
        )
        monkeypatch.setattr(
            "app.features.chat.run_creation.scope_instruction",
            lambda _scope: oversized_scope,
        )

        preview = client.post(
            f"/api/projects/{project['id']}/context-preview",
            json={
                "profile_id": profile["id"],
                "conversation_id": conversation["id"],
                "mode": "deep_research",
            },
        )
        assert preview.status_code == 422
        assert preview.json()["detail"]["message"] == "固定上下文超过模型输入上限"

        run = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"mode": "deep_research", "content": "比较两种方法"},
        )
        assert run.status_code == 422
        assert run.json()["detail"]["message"] == "固定上下文超过模型输入上限"
        assert client.get(f"/api/conversations/{conversation['id']}/messages").json() == []
