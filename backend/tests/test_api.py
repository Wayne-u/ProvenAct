from pathlib import Path
import json

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.main import app
from app.config import get_settings
from app.database import SessionLocal
from app.features.agent.models import AgentResearchSubtask, AgentTask, AgentToolExecution
from app.models import Conversation, IngestionJob, Message
from app.features.files.service import safe_relative_path
from app.features.rag.conversation_routes import _requests_full_scope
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


def test_full_scope_reset_requires_an_explicit_retrieval_instruction():
    assert _requests_full_scope("@全部资料 比较这些方案")
    assert _requests_full_scope("请从全部资料中重新检索")
    assert _requests_full_scope("不要限制文件夹，重新回答")
    assert not _requests_full_scope("这份文档解释了‘全部资料’这个字段")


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
        with SessionLocal() as session:
            saved = session.get(Conversation, conversation["id"])
            saved.active_retrieval_folder_ids_json = '["folder-a"]'
            session.add(Message(conversation_id=saved.id, role="user", content="敏感上下文"))
            session.add(
                IngestionJob(
                    knowledge_base_id=kb["id"],
                    job_type="chat",
                    status="running",
                    payload_json=json.dumps(
                        {"conversation_id": saved.id, "content": "敏感上下文"},
                        ensure_ascii=False,
                    ),
                )
            )
            session.commit()
        reset = client.post(f"/api/conversations/{conversation['id']}/retrieval-scope/reset")
        assert reset.status_code == 200
        assert reset.json()["active_retrieval_folder_ids"] == []
        with SessionLocal() as session:
            session.get(Conversation, conversation["id"]).active_retrieval_folder_ids_json = (
                '["folder-a"]'
            )
            session.commit()
        assert client.delete(f"/api/conversations/{conversation['id']}/messages").status_code == 204
        assert client.get(f"/api/conversations/{conversation['id']}/messages").json() == []
        with SessionLocal() as session:
            saved = session.get(Conversation, conversation["id"])
            assert saved.active_retrieval_folder_ids_json == "[]"
            cleared_job = session.scalar(
                select(IngestionJob).where(IngestionJob.knowledge_base_id == kb["id"])
            )
            assert cleared_job.status == "canceled"
            assert json.loads(cleared_job.payload_json) == {
                "conversation_id": conversation["id"],
                "cleared": True,
            }
        assert client.delete(f"/api/conversations/{conversation['id']}").status_code == 204
        assert client.get(f"/api/conversations/{conversation['id']}/messages").status_code == 404
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204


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
        assert go.json()["context_window"] == 200000
        assert client.delete(f"/api/model-profiles/{go.json()['id']}").status_code == 204


def test_agent_task_management():
    with TestClient(app) as client:
        authenticate(client)
        kb = client.post("/api/knowledge-bases", json={"name": "Agent 测试库"}).json()
        folder = client.post(
            f"/api/knowledge-bases/{kb['id']}/folders",
            json={"name": "研究资料", "parent_id": None},
        ).json()
        conversation = client.post(
            "/api/conversations",
            json={"knowledge_base_id": kb["id"], "title": "Agent 来源会话"},
        ).json()
        created = client.post(
            "/api/agent/tasks",
            json={
                "knowledge_base_id": kb["id"],
                "conversation_id": conversation["id"],
                "objective": "整理测试知识库中的主要观点",
                "retrieval_folder_ids": [folder["id"]],
            },
        )
        assert created.status_code == 201
        task = created.json()
        assert task["conversation_id"] == conversation["id"]
        assert task["retrieval_folder_ids"] == [folder["id"]]
        assert task["max_parallel_agents"] == 1
        assert task["stage"] == "planning"
        paused = client.post(f"/api/agent/tasks/{task['id']}/pause")
        assert paused.status_code == 200
        assert paused.json()["status"] == "paused"
        events = client.get(f"/api/agent/tasks/{task['id']}/events").json()
        assert events[0]["event_type"] == "status"
        resumed = client.post(f"/api/agent/tasks/{task['id']}/resume")
        assert resumed.json()["status"] == "queued"
        canceled = client.post(f"/api/agent/tasks/{task['id']}/cancel")
        assert canceled.json()["status"] == "canceled"
        with SessionLocal() as session:
            subtask = AgentResearchSubtask(
                task_id=task["id"],
                step_key="step_1",
                position=1,
                title="验证知识库删除能够清理研究分支",
                acceptance_criteria="研究分支及其工具记录均被删除",
            )
            session.add(subtask)
            session.flush()
            session.add(
                AgentToolExecution(
                    task_id=task["id"],
                    subtask_id=subtask.id,
                    sequence=1,
                    tool_name="list_documents",
                    arguments_json="{}",
                )
            )
            session.commit()
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204
        assert client.get(f"/api/agent/tasks/{task['id']}").status_code == 404


def test_restart_agent_task_resets_all_research_state():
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
            stored.review_round = 2
            stored.input_tokens = 1200
            stored.output_tokens = 300
            stored.plan_json = '["旧计划一", "旧计划二", "旧计划三"]'
            stored.evidence_json = '[{"document_id":"doc-old"}]'
            stored.review_json = '{"verdict":"needs_more_evidence"}'
            stored.report_markdown = "旧报告"
            stored.citations_json = '[{"document_id":"doc-old"}]'
            subtask = AgentResearchSubtask(
                task_id=stored.id,
                step_key="step_1",
                position=1,
                title="旧计划中的第一个研究步骤",
                acceptance_criteria="获得旧计划要求的证据",
                status="insufficient",
                review_json=json.dumps(
                    {
                        "summary": "现有证据没有覆盖验收条件",
                        "missing_evidence": ["缺少量化对比"],
                    },
                    ensure_ascii=False,
                ),
            )
            session.add(subtask)
            session.flush()
            session.add(
                AgentToolExecution(
                    task_id=stored.id,
                    subtask_id=subtask.id,
                    sequence=1,
                    tool_name="list_documents",
                    arguments_json="{}",
                )
            )
            session.commit()

        before_restart = client.get(f"/api/agent/tasks/{task['id']}").json()
        assert before_restart["plan_steps"][0]["review_summary"] == "现有证据没有覆盖验收条件"
        assert before_restart["plan_steps"][0]["missing_evidence"] == ["缺少量化对比"]

        regenerated = client.post(f"/api/agent/tasks/{task['id']}/restart")
        assert regenerated.status_code == 200
        body = regenerated.json()
        assert body["tool_calls_used"] == 0
        assert body["review_round"] == 0
        assert body["input_tokens"] == 0
        assert body["output_tokens"] == 0
        assert body["plan"] == []
        assert body["plan_steps"] == []
        assert body["stage"] == "planning"
        assert body["report_markdown"] == ""
        assert body["citations"] == []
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
