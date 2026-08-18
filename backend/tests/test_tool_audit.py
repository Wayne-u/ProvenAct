from uuid import uuid4

import pytest
from sqlalchemy import select

from app.features.chat.api.presenters import tool_parameter_fields
from app.features.chat.context.models import ContextArtifact
from app.features.chat.runs.models import ConversationRun, RunEvent, ToolExecution
from app.features.chat.runs.events import _audit_fields
from app.features.chat.runs.events import tool_observer
from app.features.chat.runs.audit import parse_tool_argument_audit
from app.features.projects.models import Project
from app.features.tools.shell import shell_tool
from app.persistence.database import SessionLocal
from app.persistence.startup import init_database
from app.persistence.models import Conversation, ModelProfile
from app.runtime.tools.contracts import InvokedTool, ToolRegistry, ToolResult
from app.runtime.tools.artifacts import persist_large_tool_output
from app.runtime.tools.audit import tool_execution_id
from app.runtime.tools.state import ToolActivity
from app.runtime.workspace.paths import Workspace
from tests.context_test_utils import activate_conversation, message_pair


def test_historical_task_status_reprojects_watch_policy():
    execution = ToolExecution(tool_name="task_status", status="completed")
    audit = parse_tool_argument_audit(
        '{"version":1,"arguments":{"task_id":"e5ba3d50-ca4a-4ef0-8377-a2621841c130",'
        '"action":"wait","cursor":0,"watch":{"milestone_terms":["verdict",'
        '"release_ok","fatal"],"urgent_terms":[],"min_interval_seconds":30,'
        '"silence_seconds":null}},"display":[{"label":"任务","value":'
        '"e5ba3d50-ca4a-4ef0-8377-a2621841c130"},{"label":"动作","value":'
        '"等待任务"},{"label":"游标","value":"0"}]}'
    )

    fields = tool_parameter_fields(execution, audit)

    assert fields[3].label == "里程碑关键词"
    assert fields[3].value == ["verdict", "release_ok", "fatal"]
    assert fields[4].label == "最小观察间隔"
    assert fields[4].value == "30 秒"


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
async def test_preflight_failure_keeps_redacted_arguments_and_error_status(tmp_path, monkeypatch):
    init_database()
    moments = iter([10.0, 20.0])
    monkeypatch.setattr(
        "app.features.chat.runs.events.time.perf_counter",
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
        activate_conversation(session, conversation)
        user, assistant = message_pair(conversation, "run", assistant_status="running")
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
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
    artifact_key = persist_large_tool_output(
        run_id,
        "exit-call",
        {"stdout": "full output" * 100},
        threshold_tokens=1,
    )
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
                    artifact_path=artifact_key,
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
        assert execution.id == tool_execution_id(run_id, "denied-call")
        assert shell_failure.id == tool_execution_id(run_id, "exit-call")
        assert execution.status == "error"
        assert execution.elapsed_ms == 0
        assert execution.side_effect_started is False
        assert "secret-value" not in execution.arguments_json
        argument_audit = parse_tool_argument_audit(execution.arguments_json)
        assert argument_audit.arguments["command"].startswith("curl --api-key ***")
        assert argument_audit.arguments["cwd"] == "."
        assert argument_audit.display[0].value.startswith("curl --api-key ***")
        assert shell_failure.status == "error"
        assert shell_failure.error == "Shell 命令退出码 1"
        artifact = session.scalar(select(ContextArtifact).where(ContextArtifact.run_id == run_id))
        assert artifact.storage_key == artifact_key
        assert artifact.byte_count > 0
        assert len(artifact.sha256) == 64
        failed_event = session.scalar(
            select(RunEvent).where(
                RunEvent.run_id == run_id,
                RunEvent.tool_execution_id == shell_failure.id,
                RunEvent.event_type == "tool_finished",
            )
        )
        assert failed_event.status == "failed"
