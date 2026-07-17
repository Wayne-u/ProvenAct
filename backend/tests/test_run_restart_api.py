import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.features.chat.models import ConversationRun, ResearchStep, ToolExecution
from app.main import app
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.tool_artifacts import persist_large_tool_output
from tests.api_client import authenticate, create_project


def test_restart_deep_research_creates_new_attempt_and_preserves_history(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "research-restart-project")
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={"title": "研究重启"},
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

        later_knowledge_base = client.post(
            "/api/knowledge-bases", json={"name": f"later-{run['id']}"}
        ).json()
        mounted = client.put(
            f"/api/projects/{project['id']}/knowledge-bases",
            json={"knowledge_base_ids": [later_knowledge_base["id"]]},
        )
        assert mounted.status_code == 200
        with SessionLocal() as session:
            stored = session.get(ConversationRun, run["id"])
            profile = session.get(ModelProfile, stored.model_profile_id)
            profile.is_enabled = False
            session.commit()

        rejected = client.post(f"/api/runs/{run['id']}/restart")
        assert rejected.status_code == 409
        assert (get_settings().data_dir / artifact_path).is_file()
        with SessionLocal() as session:
            assert session.scalar(
                select(ToolExecution).where(ToolExecution.run_id == run["id"])
            )
            profile = session.get(ModelProfile, run["model_profile_id"])
            profile.is_enabled = True
            session.commit()

        regenerated = client.post(f"/api/runs/{run['id']}/restart")
        assert regenerated.status_code == 200
        body = regenerated.json()
        assert body["id"] != run["id"]
        assert body["retry_of_run_id"] == run["id"]
        assert body["tool_calls_used"] == 0
        assert body["input_tokens"] == 0
        assert body["output_tokens"] == 0
        assert body["cached_input_tokens"] == 0
        assert body["model_calls"] == 0
        assert body["peak_input_tokens"] == 0
        assert body["steps"] == []
        assert body["stage"] == "queued"
        assert body["report_summary"] == ""
        assert body["scope"]["knowledge_bases"] == []
        assert (get_settings().data_dir / artifact_path).is_file()
        old_events = client.get(f"/api/runs/{run['id']}/events").json()
        assert old_events
        new_events = client.get(f"/api/runs/{body['id']}/events").json()
        assert [event["event_type"] for event in new_events] == ["accepted", "retry"]
        with SessionLocal() as session:
            chat = session.get(Conversation, conversation["id"])
            assert json.loads(chat.memory_json)["outcomes"] == [
                {"text": "旧研究成果", "source_message_id": run["assistant_message_id"]}
            ]
            assert session.scalar(
                select(ToolExecution).where(ToolExecution.run_id == run["id"])
            )
            assert session.scalar(
                select(ResearchStep).where(ResearchStep.run_id == run["id"])
            )

        assert client.get("/api/agent/tasks").status_code == 404
        assert client.post(f"/api/runs/{body['id']}/cancel").status_code == 200
