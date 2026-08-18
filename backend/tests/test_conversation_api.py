import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.features.chat.context.tail import ContextTail, TailGroup, tail_token_count
from app.features.chat.runs.models import ConversationRun
from app.features.chat.api.runs import _is_active_run_conflict
from app.features.chat.context.models import ContextGeneration, ModelCallUsage
from app.features.chat.context.state import ContextState, SourceText
from app.main import app
from app.persistence.database import SessionLocal
from app.ingestion.chunking import token_count
from app.persistence.models import Conversation, Message
from app.features.rag.runtime import rag_runtime
from tests.api_client import authenticate, create_project, post_run


def test_active_run_conflict_detection_does_not_mask_other_integrity_errors():
    active = IntegrityError(
        "insert",
        {},
        Exception("UNIQUE constraint failed: conversation_runs.conversation_id"),
    )
    unrelated = IntegrityError(
        "insert",
        {},
        Exception("UNIQUE constraint failed: messages.conversation_id, messages.seq"),
    )

    assert _is_active_run_conflict(active)
    assert not _is_active_run_conflict(unrelated)


def test_second_active_run_returns_structured_conflict(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "active-run-conflict")
        conversation = client.post(f"/api/projects/{project['id']}/conversations", json={}).json()
        first = post_run(client, conversation["id"], {"content": "first"})
        assert first.status_code == 202

        conflict = post_run(client, conversation["id"], {"content": "second"})
        assert conflict.status_code == 409
        assert conflict.json()["detail"]["code"] == "run_already_active"
        assert conflict.json()["detail"]["message"] == "当前会话已有运行中的任务"
        messages = client.get(f"/api/conversations/{conversation['id']}/messages").json()
        assert [message["content"] for message in messages if message["role"] == "user"] == [
            "first"
        ]


def test_plan_mode_preference_and_run_snapshot_are_independent(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "plan-mode-project")
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        assert conversation["agent_mode"] == "default"
        assert client.get(f"/api/conversations/{conversation['id']}/messages").json() == []

        switched = client.patch(
            f"/api/conversations/{conversation['id']}",
            json={"agent_mode": "plan"},
        )
        assert switched.status_code == 200
        assert switched.json()["agent_mode"] == "plan"
        assert client.get(f"/api/conversations/{conversation['id']}/messages").json() == []

        accepted = post_run(
            client,
            conversation["id"],
            {"content": "调查项目并给出实施计划"},
        )
        assert accepted.status_code == 202
        first_run = accepted.json()["run"]
        assert first_run["agent_mode"] == "plan"

        default_conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={"agent_mode": "default"},
        ).json()
        default_run = post_run(
            client,
            default_conversation["id"],
            {"content": "检查项目并直接处理"},
        ).json()["run"]
        assert default_run["agent_mode"] == "default"
        assert default_run["tool_schema_hash"] == first_run["tool_schema_hash"]

        locked = client.patch(
            f"/api/conversations/{conversation['id']}",
            json={"agent_mode": "default"},
        )
        assert locked.status_code == 409

        with SessionLocal.begin() as session:
            stored = session.get(ConversationRun, first_run["id"])
            assistant = session.get(Message, stored.assistant_message_id)
            stored.status = "succeeded"
            stored.stage = "done"
            assistant.status = "succeeded"
            assistant.content = "# 实施计划"

        switched_back = client.patch(
            f"/api/conversations/{conversation['id']}",
            json={"agent_mode": "default"},
        )
        assert switched_back.status_code == 200
        assert switched_back.json()["agent_mode"] == "default"
        assert client.get(f"/api/runs/{first_run['id']}").json()["agent_mode"] == "plan"

        explicit = post_run(
            client,
            conversation["id"],
            {
                "content": "再次规划",
                "agent_mode": "plan",
            },
        )
        assert explicit.status_code == 202
        assert explicit.json()["run"]["agent_mode"] == "plan"
        current = client.get("/api/conversations").json()
        listed = next(item for item in current if item["id"] == conversation["id"])
        assert listed["agent_mode"] == "default"


def test_context_budget_transfers_completed_tool_tail_to_conversation(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "context-transfer-project")
        conversation = client.post(f"/api/projects/{project['id']}/conversations", json={}).json()
        accepted = post_run(
            client,
            conversation["id"],
            {"content": "读取项目"},
        ).json()
        assert accepted["run"]["generation_id"]
        assert accepted["run"]["initial_generation_id"] == accepted["run"]["generation_id"]
        assert accepted["run"]["context_epoch"] == 0
        assert accepted["run"]["context_used_tokens"] == 0
        assert len(accepted["run"]["tool_schema_hash"]) == 64
        assert accepted["run"]["tool_protocol_version"] == 5
        run_id = accepted["run"]["id"]
        listed = {item["id"]: item for item in client.get("/api/conversations").json()}
        assert listed[conversation["id"]]["active_run_status"] == "queued"
        call_id = "read-1"
        assistant_tool = {
            "role": "assistant",
            "content": "读取文件",
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path":"a.py"}'},
                }
            ],
        }
        tool_result = {
            "role": "tool",
            "tool_call_id": call_id,
            "content": json.dumps({"summary": "读取完成", "content": "value = 1"}),
        }
        group = TailGroup(
            seq=1,
            assistant=assistant_tool,
            results=[tool_result],
            kind="evidence",
            tool_names=["read_file"],
            token_count=token_count(
                json.dumps(
                    [assistant_tool, tool_result],
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            ),
        )
        tail = ContextTail(groups=[group])
        active_tokens = tail_token_count(tail)
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            run.context_tail_json = tail.model_dump_json()
            run.context_tail_tokens = active_tokens
            run.context_epoch = 2
            run.context_used_tokens = active_tokens + 111
            session.commit()

        preview_url = f"/api/projects/{project['id']}/context-preview"
        preview_body = {
            "profile_id": conversation["chat_profile_id"],
            "conversation_id": conversation["id"],
        }
        active = client.post(preview_url, json=preview_body).json()
        assert active["active_tool_context_tokens"] == active_tokens
        assert active["active_run_id"] == run_id
        assert active["context_epoch"] == 2
        assert active["model_visible_tokens"] == active_tokens + 111
        assert active["remaining_tokens"] == (
            active["input_limit"] - active["model_visible_tokens"]
        )

        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            assistant = session.get(Message, run.assistant_message_id)
            run.status = "succeeded"
            run.stage = "done"
            assistant.status = "succeeded"
            assistant.content = "读取完成。"
            session.commit()

        listed = {item["id"]: item for item in client.get("/api/conversations").json()}
        assert listed[conversation["id"]]["active_run_status"] is None
        completed = client.post(preview_url, json=preview_body).json()
        assert completed["active_tool_context_tokens"] == 0
        assert completed["historical_tool_context_tokens"] > 0
        assert completed["dialogue_tokens"] > 0
        assert (
            completed["historical_tool_context_tokens"] + completed["dialogue_tokens"]
        ) >= active_tokens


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
            },
        )
        assert preview.status_code == 200
        budget = preview.json()
        assert budget["context_window"] > budget["input_limit"]
        assert budget["remaining_tokens"] == budget["input_limit"] - budget["used_tokens"]
        assert budget["model_visible_tokens"] == budget["used_tokens"]
        assert budget["active_run_id"] is None
        assert budget["generation_id"]
        assert budget["context_epoch"] == 0
        assert budget["compaction_trigger_tokens"] == budget["input_limit"] - 20_000
        assert budget["compaction_target_tokens"] == min(
            int(budget["input_limit"] * 0.30),
            48_000,
        )
        assert budget["compaction_trigger_ratio"] == round(
            budget["compaction_trigger_tokens"] / budget["input_limit"] * 100,
            2,
        )
        assert budget["compaction_target_ratio"] == round(
            budget["compaction_target_tokens"] / budget["input_limit"] * 100,
            2,
        )
        assert budget["used_tokens"] == (
            budget["system_tokens"]
            + budget["semantic_tokens"]
            + budget["dialogue_tokens"]
            + budget["historical_tool_context_tokens"]
            + budget["tool_schema_tokens"]
            + budget["skill_catalog_tokens"]
            + budget["active_skill_tokens"]
            + budget["active_tool_context_tokens"]
        )
        assert budget["active_tool_context_tokens"] == 0
        assert budget["semantic_tokens"] == 0
        assert budget["generation"] == 1
        assert budget["total_input_tokens"] == 0
        assert budget["total_cached_input_tokens"] == 0
        assert budget["agent_input_tokens"] == 0
        assert budget["agent_cached_input_tokens"] == 0
        assert "goals" not in budget
        with SessionLocal() as session:
            current = session.get(Conversation, conversation["id"])
            session.add_all(
                [
                    ModelCallUsage(
                        conversation_id=current.id,
                        run_id="preview-total-1",
                        generation_id=current.current_generation_id,
                        call_index=1,
                        provider="test",
                        model="test",
                        input_tokens=100,
                        cached_input_tokens=50,
                        purpose="tool_decision",
                    ),
                    ModelCallUsage(
                        conversation_id=current.id,
                        run_id="preview-total-2",
                        generation_id=current.current_generation_id,
                        call_index=1,
                        provider="test",
                        model="test",
                        input_tokens=200,
                        cached_input_tokens=150,
                        purpose="compaction",
                    ),
                ]
            )
            session.commit()
        total_budget = client.post(
            f"/api/projects/{project['id']}/context-preview",
            json={
                "profile_id": conversation["chat_profile_id"],
                "conversation_id": conversation["id"],
            },
        ).json()
        assert total_budget["total_input_tokens"] == 300
        assert total_budget["total_cached_input_tokens"] == 200
        assert total_budget["agent_input_tokens"] == 100
        assert total_budget["agent_cached_input_tokens"] == 50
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
        initial_state = client.get(f"/api/conversations/{conversation['id']}/context-state")
        assert initial_state.status_code == 200
        assert initial_state.json()["generation"] == 1
        assert initial_state.json()["state"]["goal"] is None
        compact = client.post(f"/api/conversations/{conversation['id']}/compact")
        assert compact.status_code == 200
        assert compact.json()["status"] == "not_needed"
        assert compact.json()["generation"] == 1
        assert compact.json()["trigger_tokens"] == budget["input_limit"] - 20_000
        assert compact.json()["target_tokens"] == min(
            int(budget["input_limit"] * 0.30),
            48_000,
        )
        updated = client.patch(
            f"/api/conversations/{conversation['id']}",
            json={
                "title": "手动命名",
                "thinking_enabled": True,
                "thinking_effort": "max",
                "permission_mode": "full_access",
            },
        ).json()
        assert updated["title"] == "手动命名"
        assert updated["thinking_enabled"] is True
        assert updated["thinking_effort"] == "max"
        assert updated["permission_mode"] == "full_access"
        accepted = post_run(
            client,
            conversation["id"],
            {"content": "敏感上下文"},
        )
        assert accepted.status_code == 202
        run_id = accepted.json()["run"]["id"]
        user_message_id = accepted.json()["user_message_id"]
        assert accepted.json()["run"]["max_tool_calls"] == get_settings().agent_tool_max_calls
        assert accepted.json()["run"]["cached_input_tokens"] == 0
        assert accepted.json()["run"]["model_calls"] == 0
        assert accepted.json()["run"]["peak_input_tokens"] == 0
        assert accepted.json()["run"]["permission_mode"] == "full_access"
        with SessionLocal() as session:
            stored = session.get(Conversation, conversation["id"])
            generation = session.get(ContextGeneration, stored.current_generation_id)
            generation.current_state_json = ContextState(
                goal=SourceText(
                    text="完成上下文改造",
                    source_message_ids=[user_message_id],
                )
            ).model_dump_json(exclude_none=True)
            session.commit()
        context_state = client.get(f"/api/conversations/{conversation['id']}/context-state")
        assert context_state.status_code == 200
        goal = context_state.json()["state"]["goal"]
        assert goal["text"] == "完成上下文改造"
        assert goal["source_message_ids"] == [user_message_id]
        messages = client.get(f"/api/conversations/{conversation['id']}/messages").json()
        assistant = next(item for item in messages if item["role"] == "assistant")
        assert assistant["run_id"] == run_id
        assert assistant["run_status"] == "queued"
        with SessionLocal() as session:
            pending_run = session.get(ConversationRun, run_id)
            pending_run.status = "awaiting_approval"
            pending_run.stage = "awaiting_approval"
            session.commit()
        assert client.delete(f"/api/conversations/{conversation['id']}/messages").status_code == 409
        assert client.post(f"/api/runs/{run_id}/cancel").json()["status"] == "canceled"
        assert (
            client.post(
                f"/api/conversations/{conversation['id']}/retrieval-scope/reset"
            ).status_code
            == 405
        )
        assert client.delete(f"/api/conversations/{conversation['id']}/messages").status_code == 204
        assert client.get(f"/api/conversations/{conversation['id']}/messages").json() == []
        with SessionLocal() as session:
            saved = session.get(Conversation, conversation["id"])
            generation = session.get(ContextGeneration, saved.current_generation_id)
            assert ContextState.model_validate_json(generation.current_state_json) == ContextState()
            assert saved.next_message_seq == 1
            assert saved.current_branch_id == generation.branch_id
            assert session.get(ConversationRun, run_id) is None
        archived = client.post(f"/api/conversations/{conversation['id']}/archive")
        assert archived.status_code == 200
        assert archived.json()["archived_at"] is not None
        assert all(
            item["id"] != conversation["id"] for item in client.get("/api/conversations").json()
        )
        assert any(
            item["id"] == conversation["id"]
            for item in client.get("/api/conversations", params={"archived": True}).json()
        )
        assert client.get(f"/api/conversations/{conversation['id']}/messages").status_code == 404
        assert (
            post_run(
                client,
                conversation["id"],
                {"content": "归档后不能运行", "thinking_effort": "off"},
            ).status_code
            == 409
        )
        restored = client.post(f"/api/conversations/{conversation['id']}/restore")
        assert restored.status_code == 200
        assert restored.json()["archived_at"] is None
        assert client.delete(f"/api/conversations/{conversation['id']}").status_code == 409
        assert client.post(f"/api/conversations/{conversation['id']}/archive").status_code == 200
        assert client.delete(f"/api/conversations/{conversation['id']}").status_code == 204
        assert all(
            item["id"] != conversation["id"]
            for item in client.get("/api/conversations", params={"archived": True}).json()
        )
        with SessionLocal() as session:
            assert session.get(Conversation, conversation["id"]) is None
        assert client.delete(f"/api/knowledge-bases/{kb['id']}").status_code == 204


def test_retrieval_folder_scope_applies_only_to_the_current_run(monkeypatch, tmp_path: Path):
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

        first = post_run(
            client,
            conversation["id"],
            {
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

        second = post_run(
            client,
            conversation["id"],
            {"content": "下一轮不限定范围"},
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
                "context_window": 40000,
            },
        ).json()
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={"chat_profile_id": profile["id"]},
        ).json()

        response = post_run(
            client,
            conversation["id"],
            {"content": "问" * 100_000},
        )
        assert response.status_code == 422
        assert response.json()["detail"]["message"] == "当前消息超过模型输入上限"
        assert client.get(f"/api/conversations/{conversation['id']}/messages").json() == []


def test_deep_research_mode_is_rejected(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "chat-only-project")
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={"title": "普通聊天"},
        ).json()

        run = post_run(
            client,
            conversation["id"],
            {"mode": "deep_research", "content": "比较两种方法"},
        )
        assert run.status_code == 422
        assert run.json()["detail"]["code"] == "validation_error"
        assert client.get(f"/api/conversations/{conversation['id']}/messages").json() == []
