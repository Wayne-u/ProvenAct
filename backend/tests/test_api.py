import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.features.chat.models import ConversationRun, ResearchStep, ToolExecution
from app.features.files.service import process_storage_operation, safe_relative_path
from app.features.models.client import ModelClient
from app.features.rag.router import _assert_public_web_url
from app.main import app
from app.persistence.database import SessionLocal
from app.persistence.models import (
    EMPTY_CONVERSATION_MEMORY,
    Conversation,
    DocumentFolder,
    DocumentImportSession,
    Message,
    StorageOperation,
)
from app.runtime.tool_artifacts import persist_large_tool_output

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
        assert health.json()["rag_state"] in {
            "starting",
            "unavailable",
            "warming_embedding",
            "warming_reranker",
            "ready",
            "failed",
        }
        assert "embedding_ready" in health.json()
        assert "reranker_ready" in health.json()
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
        assert payload["retrieval_unavailable_reason"] == "embedding_not_configured"
        assert client.delete(f"/api/knowledge-bases/{payload['id']}").status_code == 204


def test_folder_crud_cycle_protection_and_path_safety():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "文件夹测试库"}).json()
        folders = client.get(f"/api/knowledge-bases/{kb['id']}/folders").json()
        assert {item["name"] for item in folders} >= {"未分类", "Zotero"}
        system_folder = next(item for item in folders if item["name"] == "未分类")
        assert client.post(
            "/api/trash",
            json={"document_ids": [], "folder_ids": [system_folder["id"]]},
        ).status_code == 409

        parent = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "项目文档", "parent_id": None},
        ).json()
        child = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "时钟模块", "parent_id": parent["id"]},
        ).json()
        duplicate = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "时钟模块", "parent_id": parent["id"]},
        )
        assert duplicate.status_code == 409
        assert (
            client.patch(
                f"/api/folders/{parent['id']}", json={"parent_id": child["id"]}
            ).status_code
            == 422
        )
        renamed = client.patch(f"/api/folders/{child['id']}", json={"name": "晶振校准"})
        assert renamed.json()["name"] == "晶振校准"
        uploaded = client.post(
            f"/api/knowledge-bases/{kb['id']}/documents",
            data={"folder_id": parent["id"], "relative_paths": "项目文档/子目录/说明.md"},
            files={"files": ("说明.md", b"# test\ncontent", "text/markdown")},
        )
        assert uploaded.status_code == 202
        folders = client.get(f"/api/knowledge-bases/{kb['id']}/folders").json()
        assert len([item for item in folders if item["name"] == "项目文档"]) == 1
        imported_child = next(item for item in folders if item["name"] == "子目录")
        assert imported_child["parent_id"] == parent["id"]

        second = client.post(
            f"/api/knowledge-bases/{kb['id']}/documents",
            files={"files": ("第二份.md", b"# second\ncontent", "text/markdown")},
        )
        assert second.status_code == 202
        documents = client.get(f"/api/knowledge-bases/{kb['id']}/documents").json()["items"]
        removed = client.post(
            "/api/trash",
            json={
                "document_ids": [item["id"] for item in documents],
                "folder_ids": [],
            },
        )
        assert removed.status_code == 204
        assert client.get(f"/api/knowledge-bases/{kb['id']}/documents").json()["items"] == []
        assert client.post(
            "/api/trash",
            json={"document_ids": [], "folder_ids": [parent["id"]]},
        ).status_code == 204
        assert (
            client.get(
                f"/api/knowledge-bases/{kb['id']}/documents?folder_id={parent['id']}"
            ).status_code
            == 404
        )
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204

    for value in ("../secret.txt", "C:/secret.txt", "/root/secret.txt", "docs/./bad.txt"):
        with pytest.raises(ValueError):
            safe_relative_path(value)
    assert safe_relative_path("docs/manual/start.md").as_posix() == "docs/manual/start.md"


def test_purge_folder_cleans_canceled_directory_preview():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "回收站清理测试"}).json()
        folder = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "test", "parent_id": None},
        ).json()
        preview = client.post(
            f"/api/knowledge-bases/{kb['id']}/directory-imports/preview",
            data={"folder_id": folder["id"], "relative_paths": "资料/说明.md"},
            files={"files": ("说明.md", b"# preview", "text/markdown")},
        ).json()
        assert client.delete(f"/api/directory-imports/{preview['id']}").status_code == 204
        assert client.post(
            "/api/trash",
            json={"document_ids": [], "folder_ids": [folder["id"]]},
        ).status_code == 204
        assert client.post(
            "/api/trash/purge",
            json={"document_ids": [], "folder_ids": [folder["id"]]},
        ).status_code == 202

        with SessionLocal() as session:
            operation = session.scalar(
                select(StorageOperation).where(
                    StorageOperation.operation == "purge_folder",
                    StorageOperation.status == "queued",
                    StorageOperation.payload_json.contains(folder["id"]),
                )
            )
            assert operation
            process_storage_operation(session, operation)
            assert session.get(DocumentFolder, folder["id"]) is None
            assert session.get(DocumentImportSession, preview["id"]) is None

        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204


def test_document_source_and_reveal(monkeypatch):
    opened: list[list[str]] = []
    monkeypatch.setattr(
        "app.features.rag.document_routes.subprocess.Popen",
        lambda args: opened.append(args),
    )
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "资料打开测试"}).json()
        assert client.post(
            f"/api/knowledge-bases/{kb['id']}/documents",
            files={"files": ("说明.md", b"# open", "text/markdown")},
        ).status_code == 202
        document = client.get(f"/api/knowledge-bases/{kb['id']}/documents").json()["items"][0]
        source = client.get(f"/api/documents/{document['id']}/source")
        assert source.status_code == 200
        assert source.content == b"# open"
        assert client.post(f"/api/documents/{document['id']}/reveal").status_code == 204
        assert opened
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204


def test_file_management_tags_versions_trash_and_directory_preview():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "文件管理综合测试"}).json()
        first_folder = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "研发", "parent_id": None},
        ).json()
        second_folder = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "归档", "parent_id": None},
        ).json()
        uploaded = client.post(
            f"/api/knowledge-bases/{kb['id']}/documents",
            data={"folder_id": first_folder["id"]},
            files={"files": ("说明.md", b"# first", "text/markdown")},
        )
        assert uploaded.status_code == 202
        document = client.get(f"/api/knowledge-bases/{kb['id']}/documents").json()["items"][0]
        assert document["primary_folder_id"] == first_folder["id"]
        assert document["version_count"] == 1

        conflict = client.post(
            f"/api/knowledge-bases/{kb['id']}/documents",
            data={"folder_id": first_folder["id"]},
            files={"files": ("说明.md", b"# replacement", "text/markdown")},
        )
        assert conflict.status_code == 409
        copied = client.post(
            f"/api/knowledge-bases/{kb['id']}/documents",
            data={"folder_id": first_folder["id"], "conflict_mode": "copy"},
            files={"files": ("说明.md", b"# copy", "text/markdown")},
        )
        assert copied.status_code == 202

        tag = client.post(
            f"/api/knowledge-bases/{kb['id']}/tags", json={"name": "重点"}
        ).json()
        assert (
            client.post(
                "/api/documents/tags",
                json={
                    "document_ids": [document["id"]],
                    "add_tag_ids": [tag["id"]],
                    "remove_tag_ids": [],
                },
            ).status_code
            == 204
        )
        assert (
            client.post(
                "/api/documents/move",
                json={"document_ids": [document["id"]], "folder_id": second_folder["id"]},
            ).status_code
            == 204
        )
        filtered = client.get(
            f"/api/knowledge-bases/{kb['id']}/documents?tag_id={tag['id']}"
        ).json()
        assert [item["id"] for item in filtered["items"]] == [document["id"]]
        listed_tags = client.get(f"/api/knowledge-bases/{kb['id']}/tags")
        assert listed_tags.status_code == 200
        assert listed_tags.json()[0]["document_count"] == 1

        assert client.post(
            "/api/trash",
            json={"document_ids": [document["id"]], "folder_ids": []},
        ).status_code == 204
        assert not any(
            item["id"] == document["id"]
            for item in client.get(f"/api/knowledge-bases/{kb['id']}/documents").json()["items"]
        )
        trashed = client.get(
            f"/api/knowledge-bases/{kb['id']}/documents?trash=true"
        ).json()["items"]
        assert any(item["id"] == document["id"] for item in trashed)
        assert (
            client.post(
                "/api/trash/restore",
                json={"document_ids": [document["id"]], "folder_ids": []},
            ).status_code
            == 204
        )

        child_folder = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "子目录", "parent_id": second_folder["id"]},
        ).json()
        assert client.post(
            "/api/documents/move",
            json={"document_ids": [document["id"]], "folder_id": child_folder["id"]},
        ).status_code == 204
        assert client.post(
            "/api/trash",
            json={"document_ids": [], "folder_ids": [second_folder["id"]]},
        ).status_code == 204
        trashed_folders = client.get(
            f"/api/knowledge-bases/{kb['id']}/trash/folders"
        ).json()
        assert {item["id"] for item in trashed_folders} == {
            second_folder["id"],
            child_folder["id"],
        }
        assert next(
            item for item in trashed_folders if item["id"] == child_folder["id"]
        )["parent_id"] == second_folder["id"]
        folder_trash = client.get(
            f"/api/knowledge-bases/{kb['id']}/documents",
            params={"trash": "true", "folder_id": second_folder["id"]},
        ).json()["items"]
        assert any(item["id"] == document["id"] for item in folder_trash)
        assert client.post(
            "/api/trash/restore",
            json={"document_ids": [], "folder_ids": [second_folder["id"]]},
        ).status_code == 204

        preview = client.post(
            f"/api/knowledge-bases/{kb['id']}/directory-imports/preview",
            data={
                "folder_id": first_folder["id"],
                "relative_paths": "资料集/子目录/目录资料.md",
            },
            files={"files": ("目录资料.md", b"# directory", "text/markdown")},
        )
        assert preview.status_code == 201
        assert preview.json()["summary"] == {"new": 1}
        assert (
            client.post(f"/api/directory-imports/{preview.json()['id']}/apply").status_code
            == 202
        )
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204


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
        preview = client.get(
            f"/api/knowledge-bases/{kb['id']}/context-preview",
            params={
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
        deep_preview = client.get(
            f"/api/knowledge-bases/{kb['id']}/context-preview",
            params={
                "profile_id": conversation["chat_profile_id"],
                "conversation_id": conversation["id"],
                "mode": "deep_research",
            },
        ).json()
        assert deep_preview["tool_schema_tokens"] > 0
        assert deep_preview["available_tokens"] < deep_preview["input_limit"]
        assert deep_preview["memory_tokens"] == 0
        assert deep_preview["history_tokens"] == 0
        assert deep_preview["tool_min_tokens"] > 0
        invalid_scope = client.get(
            f"/api/knowledge-bases/{kb['id']}/context-preview",
            params={
                "profile_id": conversation["chat_profile_id"],
                "retrieval_folder_ids": "not-this-kb",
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
        assert accepted.json()["run"]["max_tool_calls"] == 8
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


def test_retrieval_folder_scope_applies_only_to_the_current_run():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "单轮范围测试库"}).json()
        folder = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "限定资料"},
        ).json()
        conversation = client.post(
            "/api/conversations",
            json={"knowledge_base_id": kb["id"]},
        ).json()

        first = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "只查这个文件夹", "retrieval_folder_ids": [folder["id"]]},
        ).json()["run"]
        assert first["retrieval_folder_ids"] == [folder["id"]]
        client.post(f"/api/runs/{first['id']}/cancel")

        second = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "下一轮不限定范围"},
        ).json()["run"]
        assert second["retrieval_folder_ids"] == []
        client.post(f"/api/runs/{second['id']}/cancel")

        messages = client.get(f"/api/conversations/{conversation['id']}/messages").json()
        user_messages = [item for item in messages if item["role"] == "user"]
        assert user_messages[0]["retrieval_folder_ids"] == [folder["id"]]
        assert user_messages[1]["retrieval_folder_ids"] == []


def test_current_message_over_profile_input_limit_returns_422():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "输入上限测试库"}).json()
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
            "/api/conversations",
            json={"knowledge_base_id": kb["id"], "chat_profile_id": profile["id"]},
        ).json()

        response = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "问" * 100_000},
        )
        assert response.status_code == 422
        assert response.json()["detail"]["message"] == "当前消息超过模型输入上限"
        assert client.get(f"/api/conversations/{conversation['id']}/messages").json() == []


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
        rejected = client.post(
            "/api/conversations",
            json={"knowledge_base_id": kb["id"], "chat_profile_id": profile["id"]},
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
        assert local.json()["max_output_tokens"] == 16000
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


def test_restart_deep_research_clears_all_run_state():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "研究重启测试库"}).json()
        conversation = client.post(
            "/api/conversations",
            json={"knowledge_base_id": kb["id"], "title": "研究重启"},
        ).json()
        created = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={
                "mode": "deep_research",
                "content": "重新研究测试资料中的主要结论",
                "max_parallel_agents": 3,
                "max_tool_calls": 16,
            },
        )
        assert created.status_code == 202
        run = created.json()["run"]
        assert run["max_parallel_agents"] == 3
        canceled = client.post(f"/api/runs/{run['id']}/cancel")
        assert canceled.json()["status"] == "canceled"
        with SessionLocal() as session:
            stored = session.get(ConversationRun, run["id"])
            assistant = session.get(Message, stored.assistant_message_id)
            assistant.status = "succeeded"
            chat = session.get(Conversation, conversation["id"])
            chat.memory_json = json.dumps(
                {
                    "version": 2,
                    "goals": [],
                    "preferences": [],
                    "constraints": [],
                    "decisions": [],
                    "facts": [],
                    "entities": [],
                    "open_items": [],
                    "outcomes": [
                        {
                            "text": "旧研究成果",
                            "source_message_id": assistant.id,
                        }
                    ],
                },
                ensure_ascii=False,
            )
            stored.status = "succeeded"
            stored.stage = "done"
            stored.tool_calls_used = 10
            stored.input_tokens = 1200
            stored.output_tokens = 300
            stored.cached_input_tokens = 800
            stored.model_calls = 5
            stored.peak_input_tokens = 600
            stored.report_summary = "旧摘要"
            step = ResearchStep(
                run_id=stored.id,
                step_key="step_1",
                position=1,
                title="旧研究步骤",
                acceptance_criteria="旧验收条件",
                status="insufficient",
            )
            session.add(step)
            session.flush()
            session.add(
                ToolExecution(
                    run_id=stored.id,
                    step_id=step.id,
                    call_id="old-call",
                    tool_name="list_documents",
                    arguments_json="[]",
                )
            )
            session.commit()
        artifact_path = persist_large_tool_output(
            run["id"],
            "old-call",
            {"text": "旧工具输出" * 100},
            threshold_tokens=1,
        )
        assert (get_settings().data_dir / artifact_path).is_file()

        regenerated = client.post(f"/api/runs/{run['id']}/restart")
        assert regenerated.status_code == 200
        body = regenerated.json()
        assert body["tool_calls_used"] == 0
        assert body["input_tokens"] == 0
        assert body["output_tokens"] == 0
        assert body["cached_input_tokens"] == 0
        assert body["model_calls"] == 0
        assert body["peak_input_tokens"] == 0
        assert body["steps"] == []
        assert body["stage"] == "queued"
        assert body["report_summary"] == ""
        assert not (get_settings().data_dir / artifact_path).exists()
        events = client.get(f"/api/runs/{run['id']}/events").json()
        assert len(events) == 1
        with SessionLocal() as session:
            chat = session.get(Conversation, conversation["id"])
            assert json.loads(chat.memory_json)["outcomes"] == []
            assert not session.scalar(
                select(ToolExecution).where(ToolExecution.run_id == run["id"])
            )
            assert not session.scalar(
                select(ResearchStep).where(ResearchStep.run_id == run["id"])
            )

        assert client.get("/api/agent/tasks").status_code == 404
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204
