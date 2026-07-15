from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.features.chat.models import ConversationRun, ToolApproval
from app.main import app
from app.persistence.database import SessionLocal


TEST_PASSWORD = "TestAdminPassword!2026"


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
        if response.json()["must_change_password"]:
            client.headers["X-CSRF-Token"] = client.cookies["rag_csrf"]
            response = client.post(
                "/api/auth/change-password",
                json={"current_password": initial["password"], "new_password": TEST_PASSWORD},
            )
    assert response.status_code == 200
    client.headers["X-CSRF-Token"] = client.cookies["rag_csrf"]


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


def test_run_persists_canonical_workspace_and_code_capability(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        profile = next(
            item for item in client.get("/api/model-profiles").json()
            if item["kind"] == "chat" and item["is_enabled"]
        )
        knowledge_base = client.post(
            "/api/knowledge-bases",
            json={"name": "代码工作区运行"},
        ).json()
        conversation = client.post(
            "/api/conversations",
            json={
                "knowledge_base_id": knowledge_base["id"],
                "chat_profile_id": profile["id"],
            },
        ).json()
        response = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={
                "mode": "chat",
                "content": "检查仓库",
                "chat_profile_id": profile["id"],
                "code_tools_enabled": True,
                "workspace_root": str(tmp_path / "."),
            },
        )

    assert response.status_code == 202
    run = response.json()["run"]
    assert run["code_tools_enabled"] is True
    assert Path(run["workspace_root"]) == tmp_path.resolve()


def test_approval_persists_reuses_rules_and_closes_pending_on_cancel(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        profile = next(
            item for item in client.get("/api/model-profiles").json()
            if item["kind"] == "chat" and item["is_enabled"]
        )
        knowledge_base = client.post(
            "/api/knowledge-bases",
            json={"name": "命令审批运行"},
        ).json()
        conversation = client.post(
            "/api/conversations",
            json={"knowledge_base_id": knowledge_base["id"], "chat_profile_id": profile["id"]},
        ).json()
        accepted = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={
                "mode": "chat",
                "content": "执行命令",
                "chat_profile_id": profile["id"],
                "code_tools_enabled": True,
                "workspace_root": str(tmp_path),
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
                details_json=(
                    '{"argv":["custom-tool"],"cwd":".",'
                    '"rule_scope":"本次运行内相同规则"}'
                ),
            )
            reused = ToolApproval(
                run_id=run.id,
                call_id="call-2",
                tool_name="execute_command",
                rule_key="rule-1",
                reason="命令需要用户批准",
                risk_types_json='["unknown_program"]',
                targets_json='["workspace"]',
                details_json='{"argv":["custom-tool"],"cwd":"."}',
            )
            session.add_all([approval, reused])
            session.commit()
            approval_id, reused_id = approval.id, reused.id

        snapshot = client.get(f"/api/runs/{accepted['id']}").json()
        assert snapshot["status"] == "awaiting_approval"
        assert len(snapshot["pending_approvals"]) == 2
        assert snapshot["pending_approvals"][0]["argv"] == ["custom-tool"]
        decided = client.post(
            f"/api/runs/{accepted['id']}/approvals/{approval_id}",
            json={"decision": "approve"},
        )

    assert decided.status_code == 200
    assert decided.json()["status"] == "queued"
    assert decided.json()["pending_approvals"] == []
    with SessionLocal() as session:
        approval = session.get(ToolApproval, approval_id)
        reused = session.get(ToolApproval, reused_id)
        run = session.get(ConversationRun, accepted["id"])
        assert approval.status == "approved"
        assert reused.status == "approved"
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
