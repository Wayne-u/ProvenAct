import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.features.chat.context.history import run_history_turns
from app.features.chat.context.models import ContextGeneration
from app.features.chat.runs.manual_shell import process_manual_shell_run
from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.main import app
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message
from tests.api_client import authenticate, create_project


pytestmark = pytest.mark.skipif(
    os.name != "nt" or shutil.which("pwsh") is None,
    reason="PowerShell 7 shell is Windows-only",
)


def test_manual_shell_streams_audits_and_appends_stable_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("PROVENACT_MANUAL_SHELL_TEST", "inherited-value")
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "manual-shell-project")
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        with SessionLocal() as session:
            stored = session.get(Conversation, conversation["id"])
            generation = session.get(ContextGeneration, stored.current_generation_id)
            stable_prefix = generation.stable_prefix_hash

        accepted = client.post(
            f"/api/conversations/{conversation['id']}/shell",
            json={"command": "Write-Output $env:PROVENACT_MANUAL_SHELL_TEST"},
        )
        assert accepted.status_code == 202
        run_id = accepted.json()["run"]["id"]
        assert accepted.json()["run"]["run_kind"] == "manual_shell"
        asyncio.run(process_manual_shell_run(run_id))

        completed = client.get(f"/api/runs/{run_id}").json()
        assert completed["status"] == "succeeded"
        assert completed["model_calls"] == 0
        assert completed["permission_mode"] == "full_access"
        assert client.post(f"/api/runs/{run_id}/restart").status_code == 409
        checkpoints = client.get(
            f"/api/conversations/{conversation['id']}/checkpoints"
        )
        assert checkpoints.status_code == 200
        assert checkpoints.json()[0] == {
            "run_id": run_id,
            "run_kind": "manual_shell",
            "status": "succeeded",
            "prompt": "!Write-Output $env:PROVENACT_MANUAL_SHELL_TEST",
            "generation": 2,
            "workspace_change_count": 0,
            "added_lines": 0,
            "deleted_lines": 0,
            "changed_paths": [],
            "is_current": True,
            "created_at": checkpoints.json()[0]["created_at"],
        }

        events = client.get(f"/api/runs/{run_id}/events").json()
        finished = next(item for item in events if item["event_type"] == "manual_shell_finished")
        assert "inherited-value" in finished["detail"]
        assert finished["tool"]["artifact_available"] is True
        assert not any(item["event_type"] == "awaiting_approval" for item in events)

        messages = client.get(f"/api/conversations/{conversation['id']}/messages").json()
        assert [item["run_kind"] for item in messages] == ["manual_shell", "manual_shell"]
        assert [item["run_id"] for item in messages] == [run_id, run_id]
        with SessionLocal() as session:
            stored = session.get(Conversation, conversation["id"])
            generation = session.get(ContextGeneration, stored.current_generation_id)
            assert generation.stable_prefix_hash == stable_prefix
            db_messages = list(
                session.query(Message)
                .filter(Message.conversation_id == conversation["id"])
                .order_by(Message.seq)
            )
            turns = run_history_turns(session, stored, db_messages)
            assert [message["role"] for message in turns[0]] == [
                "user",
                "assistant",
                "tool",
                "assistant",
            ]
            assert turns[0][0]["content"].startswith("!Write-Output")
            projection = json.loads(turns[0][2]["content"])
            assert projection["trust"] == "untrusted"
            assert "inherited-value" in projection["stdout"]
            execution = session.query(ToolExecution).filter_by(run_id=run_id).one()
            assert execution.status == "completed"
            assert session.get(ConversationRun, run_id).context_tail_tokens > 0
