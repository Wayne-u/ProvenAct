import os
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.features.projects.shell_policy import default_shell_policy, policy_hash
from app.features.chat.attachments import (
    attachment_input_path,
    message_attachments,
    prompt_content,
)
from app.features.tools.shell import shell_tool
from app.features.tools.shell_permission import ShellPermissionPolicy
from app.main import app
from app.persistence.database import SessionLocal
from app.runtime.tools.artifacts import delete_run_artifacts
from app.runtime.tools.contracts import ToolContext, ToolRegistry
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.workspace.paths import Workspace
from tests.api_client import authenticate, create_project, post_run

PNG = b"\x89PNG\r\n\x1a\n" + b"test-image"


@pytest.mark.parametrize(
    ("supports_vision", "warning_count"),
    [(False, 1), (True, 0)],
)
def test_image_attachment_respects_model_vision_setting(
    tmp_path: Path,
    supports_vision: bool,
    warning_count: int,
):
    with TestClient(app) as client:
        authenticate(client)
        profile = client.post(
            "/api/model-profiles",
            json={
                "name": f"视觉测试-{supports_vision}",
                "kind": "chat",
                "provider": "ollama",
                "base_url": "http://localhost:11434/v1",
                "model": "vision-test",
                "supports_vision": supports_vision,
                "is_enabled": True,
            },
        ).json()
        project = create_project(client, tmp_path / f"vision-{supports_vision}")
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={"chat_profile_id": profile["id"]},
        ).json()

        accepted = post_run(
            client,
            conversation["id"],
            {
                "content": "",
                "chat_profile_id": profile["id"],
                "attachment_ordinals": [1],
            },
            files=[("files", ("tiny.png", PNG, "image/png"))],
        )

        assert accepted.status_code == 202
        result = accepted.json()
        assert len(result["warnings"]) == warning_count
        messages = client.get(f"/api/conversations/{conversation['id']}/messages").json()
        user = next(message for message in messages if message["role"] == "user")
        assert user["content"] == ""
        assert user["attachments"][0] == {
            "id": user["attachments"][0]["id"],
            "ordinal": 1,
            "display_name": "tiny.png",
            "mime_type": "image/png",
            "size_bytes": len(PNG),
            "is_image": True,
        }
        attachment_id = user["attachments"][0]["id"]
        downloaded = client.get(f"/api/attachments/{attachment_id}/content")
        assert downloaded.status_code == 200
        assert downloaded.content == PNG
        assert downloaded.headers["content-type"] == "image/png"

        with SessionLocal() as session:
            attachments = message_attachments(session, result["user_message_id"])
            content = prompt_content(
                "",
                attachments,
                run_id=result["run"]["id"],
                supports_vision=supports_vision,
            )
            if supports_vision:
                assert isinstance(content, list)
                assert content[-1]["image_url"]["url"].startswith("data:image/png;base64,")
            else:
                assert isinstance(content, str)
                assert "@attachment/" not in content
                assert "path=\"" in content
            path = attachment_input_path(result["run"]["id"], attachments[0])
            assert attachments[0].id == attachment_id
            assert path.read_bytes() == PNG
            assert f"/{result['run']['id']}/inputs/attachments/" in path.as_posix()


def test_attachment_validation_rejects_mismatched_ordinals(tmp_path: Path):
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "invalid-attachment")
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()

        response = post_run(
            client,
            conversation["id"],
            {"content": "检查", "attachment_ordinals": []},
            files=[("files", ("note.txt", b"hello", "text/plain"))],
        )

        assert response.status_code == 422
        assert response.json()["detail"]["message"] == "附件序号与文件数量不一致"
        assert client.get(f"/api/conversations/{conversation['id']}/messages").json() == []


@pytest.mark.skipif(
    os.name != "nt" or shutil.which("pwsh") is None,
    reason="Attachment Shell chain requires PowerShell 7",
)
@pytest.mark.asyncio
async def test_shell_uses_real_run_bound_attachment_path(tmp_path: Path):
    project_root = tmp_path / "attachment-shell"
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, project_root)
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        accepted = post_run(
            client,
            conversation["id"],
            {"content": "读取附件", "attachment_ordinals": [1]},
            files=[("files", ("note.txt", b"attachment content", "text/plain"))],
        ).json()
        run_id = accepted["run"]["id"]

    with SessionLocal() as session:
        attachment = message_attachments(session, accepted["user_message_id"])[0]
        input_path = attachment_input_path(run_id, attachment)

    workspace = Workspace.open(str(project_root))
    policy = default_shell_policy()
    runtime = ToolRuntime(
        ToolRegistry([shell_tool(workspace)]),
        policy=ShellPermissionPolicy(
            workspace,
            policy,
            policy_hash(policy),
            preapproved_tools=lambda: frozenset({"shell"}),
        ),
    )
    escaped_input = str(input_path).replace("'", "''")
    command = f"Get-Content -Raw -Encoding utf8 '{escaped_input}'"
    prepared = runtime.prepare("shell", {"command": command})
    decision = (await runtime.preflight(ToolContext(run_id), [("call", prepared)]))["call"]

    try:
        assert decision.action == "allow"
        planned_command = decision.execution_context["shell_plan"]["command"]
        assert planned_command == command
        assert f"/{run_id}/inputs/attachments/" in planned_command.replace("\\", "/")
        invoked = await runtime.invoke(
            ToolContext(run_id),
            prepared,
            artifact_call_id="call",
            preflight_context=decision.execution_context,
        )
        assert invoked.result.data["exit_code"] == 0
        assert invoked.result.data["stdout_tail"].strip() == "attachment content"
    finally:
        delete_run_artifacts([run_id])
