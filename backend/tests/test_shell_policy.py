import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.features.chat.runs.models import ConversationRun
from app.features.chat.runs.lifecycle import create_conversation_run
from app.features.chat.api.schemas import RunCreate
from app.features.projects.models import Project
from app.features.projects.shell_policy import (
    ShellPermissionRule,
    matching_action,
)
from app.main import app
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, ModelProfile
from app.runtime.workspace.paths import Workspace
from tests.context_test_utils import activate_conversation
from tests.api_client import authenticate


def _create_project(client: TestClient, root: Path) -> str:
    return client.post("/api/projects", json={"root_path": str(root)}).json()["id"]


def _cleanup_project(client: TestClient, project_id: str) -> None:
    assert client.post(f"/api/projects/{project_id}/archive").status_code == 200
    assert client.delete(f"/api/projects/{project_id}").status_code == 204


def test_permission_rules_use_last_case_insensitive_match():
    rules = [
        ShellPermissionRule(pattern="*", action="allow"),
        ShellPermissionRule(pattern="Remove-Item *", action="ask"),
        ShellPermissionRule(pattern="Remove-Item ./cache/*", action="deny"),
    ]

    assert matching_action(rules, "remove-item ./other/file.txt") == (
        "ask",
        "Remove-Item *",
    )
    assert matching_action(rules, "REMOVE-ITEM ./CACHE/a.txt") == (
        "deny",
        "Remove-Item ./cache/*",
    )


def test_project_shell_policy_default_save_conflict_invalid_and_delete(tmp_path: Path):
    project_root = tmp_path / "shell-policy-project"
    project_root.mkdir()
    with TestClient(app) as client:
        authenticate(client)
        project_id = _create_project(client, project_root)
        default = client.get(f"/api/projects/{project_id}/shell-policy")
        assert default.status_code == 200
        assert default.json()["source"] == "default"
        assert default.json()["status"] == "valid"
        assert default.json()["file_sha256"] == ""
        assert default.json()["policy"]["permission"]["shell"] == [
            {"pattern": "*", "action": "allow"}
        ]

        custom_policy = {
            "version": 2,
            "permission": {
                "shell": [
                    {"pattern": "*", "action": "allow"},
                    {"pattern": "Remove-Item *", "action": "ask"},
                ],
                "external_directory_read": [{"pattern": "*", "action": "ask"}],
                "external_directory_write": [{"pattern": "*", "action": "deny"}],
                "doom_loop": "deny",
            },
        }
        saved = client.put(
            f"/api/projects/{project_id}/shell-policy",
            json={"policy": custom_policy, "expected_sha256": ""},
        )
        assert saved.status_code == 200
        saved_body = saved.json()
        assert saved_body["source"] == "file"
        assert saved_body["status"] == "valid"
        assert len(saved_body["file_sha256"]) == 64
        assert len(saved_body["policy_hash"]) == 64
        policy_path = project_root / ".provenact" / "permissions.json"
        assert json.loads(policy_path.read_text(encoding="utf-8")) == custom_policy

        conflict = client.put(
            f"/api/projects/{project_id}/shell-policy",
            json={"policy": custom_policy, "expected_sha256": ""},
        )
        assert conflict.status_code == 409
        assert conflict.json()["detail"]["code"] == "shell_policy_changed"

        policy_path.write_text('{"version": 1}', encoding="utf-8")
        invalid = client.get(f"/api/projects/{project_id}/shell-policy")
        assert invalid.status_code == 200
        assert invalid.json()["status"] == "invalid"
        assert invalid.json()["policy"] is None
        assert invalid.json()["errors"]

        policy_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "permission": {
                        "shell": [{"pattern": "*", "action": "allow"}],
                        "external_directory": [{"pattern": "*", "action": "ask"}],
                        "doom_loop": "ask",
                    },
                }
            ),
            encoding="utf-8",
        )
        legacy = client.get(f"/api/projects/{project_id}/shell-policy")
        assert legacy.status_code == 200
        assert legacy.json()["status"] == "invalid"
        assert legacy.json()["policy"] is None

        deleted = client.delete(
            f"/api/projects/{project_id}/shell-policy",
            params={"expected_sha256": legacy.json()["file_sha256"]},
        )
        assert deleted.status_code == 200
        assert deleted.json()["source"] == "default"
        assert not policy_path.exists()
        _cleanup_project(client, project_id)


def test_project_shell_policy_rejects_invalid_schema_and_control_path(tmp_path: Path):
    project_root = tmp_path / "invalid-shell-policy-project"
    project_root.mkdir()
    with TestClient(app) as client:
        authenticate(client)
        project_id = _create_project(client, project_root)
        invalid_schema = client.put(
            f"/api/projects/{project_id}/shell-policy",
            json={
                "policy": {
                    "version": 2,
                    "permission": {
                        "shell": [],
                        "external_directory_read": [{"pattern": "*", "action": "ask"}],
                        "external_directory_write": [{"pattern": "*", "action": "ask"}],
                        "doom_loop": "ask",
                    },
                },
                "expected_sha256": "",
            },
        )
        assert invalid_schema.status_code == 422

        (project_root / ".provenact").write_text("not a directory", encoding="utf-8")
        blocked = client.put(
            f"/api/projects/{project_id}/shell-policy",
            json={
                "policy": {
                    "version": 2,
                    "permission": {
                        "shell": [{"pattern": "*", "action": "allow"}],
                        "external_directory_read": [{"pattern": "*", "action": "ask"}],
                        "external_directory_write": [{"pattern": "*", "action": "ask"}],
                        "doom_loop": "ask",
                    },
                },
                "expected_sha256": "",
            },
        )
        assert blocked.status_code == 422
        assert blocked.json()["detail"]["code"] == "invalid_shell_policy_path"
        _cleanup_project(client, project_id)


def test_invalid_project_policy_creates_chat_run_without_shell(tmp_path: Path):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    (tmp_path / ".provenact").write_text("not a directory", encoding="utf-8")

    with SessionLocal() as session:
        profile = session.scalar(
            select(ModelProfile).where(
                ModelProfile.kind == "chat",
                ModelProfile.is_enabled.is_(True),
            )
        )
        project = Project(
            name=f"invalid-policy-{tmp_path.name}",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add(project)
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        activate_conversation(session, conversation)

        run = create_conversation_run(
            session,
            conversation,
            RunCreate(content="读取项目文件"),
        )

        assert isinstance(run, ConversationRun)
        assert run.shell_policy_json == ""
        assert run.shell_policy_hash == ""
        session.rollback()
