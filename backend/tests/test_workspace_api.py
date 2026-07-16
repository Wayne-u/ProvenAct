import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.features.chat.models import ConversationRun, ToolApproval
from app.main import app
from app.persistence.database import SessionLocal
from tests.api_client import authenticate


def test_workspace_browser_requires_authentication_and_lists_only_directories(tmp_path: Path):
    (tmp_path / "source").mkdir()
    (tmp_path / "file.txt").write_text("not listed", encoding="utf-8")
    with TestClient(app) as client:
        assert client.get("/api/workspaces/roots").status_code == 401
        authenticate(client)
        roots = client.get("/api/workspaces/roots")
        assert roots.status_code == 200
        assert roots.json()["roots"]
        listing = client.get("/api/workspaces/browse", params={"path": str(tmp_path)})

    assert listing.status_code == 200
    assert listing.json()["directories"] == [
        {"name": "source", "path": str(tmp_path / "source")}
    ]


def test_run_persists_project_workspace_and_code_scope(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        profile = next(
            item for item in client.get("/api/model-profiles").json()
            if item["kind"] == "chat" and item["is_enabled"]
        )
        project = client.post(
            "/api/projects", json={"root_path": str(tmp_path)}
        ).json()
        assert client.post(
            f"/api/projects/{project['id']}/conversations",
            json={"knowledge_base_id": "legacy"},
        ).status_code == 422
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={"chat_profile_id": profile["id"]},
        ).json()
        assert client.post(
            f"/api/projects/{project['id']}/context-preview",
            json={"profile_id": profile["id"], "workspace_root": str(tmp_path)},
        ).status_code == 422
        assert client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={
                "content": "旧字段不能被静默忽略",
                "workspace_root": str(tmp_path),
                "code_tools_enabled": False,
                "retrieval_folder_ids": [],
            },
        ).status_code == 422
        response = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={
                "mode": "chat",
                "content": "检查仓库",
                "chat_profile_id": profile["id"],
            },
        )
        assert response.status_code == 202
        run = response.json()["run"]
        assert Path(run["workspace_root"]) == tmp_path.resolve()
        assert run["scope"]["knowledge_bases"] == []
        assert client.post(f"/api/runs/{run['id']}/cancel").status_code == 200


def test_approval_is_call_scoped_and_closes_pending_on_cancel(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        profile = next(
            item for item in client.get("/api/model-profiles").json()
            if item["kind"] == "chat" and item["is_enabled"]
        )
        project = client.post(
            "/api/projects", json={"root_path": str(tmp_path)}
        ).json()
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={"chat_profile_id": profile["id"]},
        ).json()
        accepted = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={
                "mode": "chat",
                "content": "执行命令",
                "chat_profile_id": profile["id"],
            },
        ).json()["run"]
        with SessionLocal() as session:
            run = session.get(ConversationRun, accepted["id"])
            run.status = "awaiting_approval"
            run.stage = "awaiting_approval"
            run.tool_checkpoint_json = '{"pending_calls":[{"id":"call-1"}]}'
            approval = ToolApproval(
                run_id=run.id,
                call_id="call-1",
                tool_name="execute_command",
                rule_key="rule-1",
                reason="命令需要用户批准",
                risk_types_json='["unknown_program"]',
                targets_json='["workspace"]',
                details_json=json.dumps({
                    "permission_requests": [{
                        "permission": "shell",
                        "patterns": ["custom-tool"],
                        "always_patterns": ["custom-tool *"],
                        "details": {"argv": ["custom-tool"], "cwd": "."},
                    }],
                    "execution_context": {},
                }),
            )
            reused = ToolApproval(
                run_id=run.id,
                call_id="call-2",
                tool_name="execute_command",
                rule_key="rule-1",
                reason="命令需要用户批准",
                risk_types_json='["unknown_program"]',
                targets_json='["workspace"]',
                details_json=json.dumps({
                    "permission_requests": [{
                        "permission": "shell",
                        "patterns": ["custom-tool"],
                        "always_patterns": ["custom-tool *"],
                        "details": {"argv": ["custom-tool"], "cwd": "."},
                    }],
                    "execution_context": {},
                }),
            )
            session.add_all([approval, reused])
            session.commit()
            approval_id, reused_id = approval.id, reused.id

        snapshot = client.get(f"/api/runs/{accepted['id']}").json()
        assert snapshot["status"] == "awaiting_approval"
        assert len(snapshot["pending_approvals"]) == 2
        assert snapshot["pending_approvals"][0]["command"] == "custom-tool"
        decided = client.post(
            f"/api/runs/{accepted['id']}/approvals/{approval_id}",
            json={"decision": "once"},
        )
        assert decided.status_code == 200
        assert decided.json()["status"] == "awaiting_approval"
        assert [item["id"] for item in decided.json()["pending_approvals"]] == [
            reused_id
        ]
        resumed = client.post(
            f"/api/runs/{accepted['id']}/approvals/{reused_id}",
            json={"decision": "once"},
        )

    assert resumed.status_code == 200
    assert resumed.json()["status"] == "queued"
    assert resumed.json()["pending_approvals"] == []
    with SessionLocal() as session:
        approval = session.get(ToolApproval, approval_id)
        reused = session.get(ToolApproval, reused_id)
        run = session.get(ConversationRun, accepted["id"])
        assert approval.status == "approved"
        assert reused.status == "approved"
        assert approval.decision == reused.decision == "once"
        assert run.tool_checkpoint_json != "{}"
        run.status = "awaiting_approval"
        run.stage = "awaiting_approval"
        pending = ToolApproval(
            run_id=run.id,
            call_id="call-3",
            tool_name="execute_command",
            rule_key="rule-2",
            reason="命令需要用户批准",
            details_json='{"argv":["another-tool"],"cwd":"."}',
        )
        session.add(pending)
        session.commit()
        pending_id = pending.id

    with TestClient(app) as client:
        authenticate(client)
        canceled = client.post(f"/api/runs/{accepted['id']}/cancel")

    assert canceled.status_code == 200
    assert canceled.json()["status"] == "canceled"
    assert canceled.json()["pending_approvals"] == []
    with SessionLocal() as session:
        run = session.get(ConversationRun, accepted["id"])
        assert session.get(ToolApproval, pending_id).status == "canceled"
        assert run.tool_checkpoint_json == "{}"
