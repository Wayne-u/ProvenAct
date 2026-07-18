import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.features.chat.models import ConversationRun, RunEvent, ToolExecution
from app.features.chat.run_events import _audit_fields
from app.features.chat.run_events import tool_observer
from app.features.projects.models import Project
from app.features.tools.shell import shell_tool
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.tool_contracts import InvokedTool, ToolRegistry, ToolResult
from app.runtime.tool_state import ToolActivity
from app.runtime.workspace.paths import Workspace


def test_shell_audit_fields_redact_credential_arguments(tmp_path):
    registry = ToolRegistry([shell_tool(Workspace.open(str(tmp_path)))])

    _, effect, fields = _audit_fields(
        registry,
        "shell",
        {
            "command": "curl --api-key secret-value https://example.test",
            "cwd": ".",
            "timeout_seconds": 30,
        },
    )

    assert effect == "mutating"
    command = next(item["value"] for item in fields if item["label"] == "命令")
    assert "secret-value" not in command
    assert "--api-key ***" in command


@pytest.mark.asyncio
async def test_preflight_failure_keeps_redacted_arguments_and_error_status(
    tmp_path, monkeypatch
):
    init_database()
    moments = iter([10.0, 20.0])
    monkeypatch.setattr(
        "app.features.chat.run_events.time.perf_counter",
        lambda: next(moments),
    )
    workspace = Workspace.open(str(tmp_path))
    registry = ToolRegistry([shell_tool(workspace)])
    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"audit-{uuid4()}",
            kind="chat",
            provider="openai_compatible",
            base_url="https://example.invalid/v1",
            model="test",
            context_window=32_000,
            max_output_tokens=2_000,
        )
        project = Project(
            name=f"audit-{uuid4()}",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        session.add(conversation)
        session.flush()
        user = Message(conversation_id=conversation.id, role="user", content="run")
        assistant = Message(
            conversation_id=conversation.id,
            role="assistant",
            content="",
            status="running",
        )
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            model_profile_id=profile.id,
            scope_json="{}",
            workspace_root=str(workspace.root),
            status="running",
        )
        session.add(run)
        session.commit()
        run_id = run.id

    arguments = {
        "command": "curl --api-key secret-value https://example.test",
        "cwd": ".",
        "timeout_seconds": 30,
    }
    observe = tool_observer(run_id, registry)
    await observe(ToolActivity("planned", "denied-call", "shell", arguments))
    await observe(
        ToolActivity(
            "failed",
            "denied-call",
            "shell",
            arguments,
            error="Shell 命令不能包含凭据或密钥参数",
        )
    )
    await observe(ToolActivity("planned", "exit-call", "shell", arguments))
    await observe(ToolActivity("started", "exit-call", "shell", arguments))
    await observe(
        ToolActivity(
            "finished",
            "exit-call",
            "shell",
            arguments,
            invoked=InvokedTool(
                "shell",
                "运行 Shell 命令",
                [],
                ToolResult(
                    {"exit_code": 1},
                    "Shell 命令退出码 1",
                    is_error=True,
                ),
            ),
        )
    )

    with SessionLocal() as session:
        executions = list(
            session.scalars(
                select(ToolExecution)
                .where(ToolExecution.run_id == run_id)
                .order_by(ToolExecution.created_at)
            )
        )
        execution, shell_failure = executions
        assert execution.status == "error"
        assert execution.elapsed_ms == 0
        assert execution.side_effect_started is False
        assert "secret-value" not in execution.arguments_json
        assert json.loads(execution.arguments_json)[0]["value"].startswith(
            "curl --api-key ***"
        )
        assert shell_failure.status == "error"
        assert shell_failure.error == "Shell 命令退出码 1"
        failed_event = session.scalar(
            select(RunEvent).where(
                RunEvent.run_id == run_id,
                RunEvent.tool_execution_id == shell_failure.id,
                RunEvent.event_type == "tool_finished",
            )
        )
        assert failed_event.status == "failed"
