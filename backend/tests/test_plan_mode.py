import os
import shutil
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.features.chat.api.schemas import RunCreate
from app.features.chat.context.store import initialize_conversation_context
from app.features.chat.runs.lifecycle import create_conversation_run
from app.features.chat.runs.models import (
    ConversationRun,
    ToolExecution,
    WorkspacePatch,
)
from app.features.chat.runs.service import process_chat_run
from app.features.network.runtime import RunNetworkSnapshot
from app.features.projects.models import Project
from app.features.projects.shell_policy import default_shell_policy, policy_hash
from app.features.skills.tools import skill_tools
from app.features.tools.shell_permission import ShellPermissionPolicy
from app.features.tools.web_search import network_tools
from app.features.tools.workspace_tools import chat_workspace_tools
from app.runtime.context import stable_prefix_hash
from app.runtime.tools.contracts import ToolContext, ToolRegistry
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.workspace.paths import Workspace
from app.features.chat.prompts import (
    BASE_PROMPT,
    EVIDENCE_PROMPT,
    agent_mode_message,
)
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, Message, ModelProfile


pytestmark = pytest.mark.skipif(
    os.name != "nt" or shutil.which("pwsh") is None,
    reason="Plan Shell policy tests require PowerShell 7",
)


@pytest.mark.asyncio
async def test_plan_mode_allows_reads_and_denies_every_mutating_profile(
    tmp_path: Path,
):
    workspace = Workspace.open(str(tmp_path))
    (tmp_path / "source.txt").write_text("value", encoding="utf-8")
    policy = default_shell_policy()
    specs = [
        *chat_workspace_tools(workspace),
        *skill_tools("run", workspace),
    ]
    runtime = ToolRuntime(
        ToolRegistry(specs),
        policy=ShellPermissionPolicy(
            workspace,
            policy,
            policy_hash(policy),
        ),
    )
    calls = [
        (
            "read",
            runtime.prepare("read_file", {"path": "source.txt"}),
        ),
        (
            "edit",
            runtime.prepare(
                "edit_file",
                {
                    "operation": "create",
                    "path": "created.txt",
                    "new_text": "changed",
                },
            ),
        ),
        (
            "shell-read",
            runtime.prepare("shell", {"command": "Get-Content source.txt"}),
        ),
        (
            "shell-write",
            runtime.prepare("shell", {"command": "Set-Content source.txt changed"}),
        ),
        (
            "shell-background-write",
            runtime.prepare(
                "shell",
                {
                    "command": "Set-Content source.txt changed",
                    "background": True,
                },
            ),
        ),
        (
            "cancel",
            runtime.prepare(
                "task_cancel",
                {"task_id": "00000000-0000-0000-0000-000000000000"},
            ),
        ),
        (
            "script",
            runtime.prepare(
                "run_skill_script",
                {"path": "@skill/scripts/check.py"},
            ),
        ),
        (
            "install",
            runtime.prepare(
                "install_skill",
                {"source": "skills/example"},
            ),
        ),
    ]

    decisions = await runtime.preflight(
        ToolContext("plan-run", agent_mode="plan"),
        calls,
    )

    assert decisions["read"].action == "allow"
    assert decisions["shell-read"].action == "allow"
    for call_id in (
        "edit",
        "shell-write",
        "shell-background-write",
        "cancel",
        "script",
        "install",
    ):
        assert decisions[call_id].action == "deny"
        assert decisions[call_id].failure_code == "POLICY_DENIED"
    assert not (tmp_path / "created.txt").exists()
    assert (tmp_path / "source.txt").read_text(encoding="utf-8") == "value"


@pytest.mark.asyncio
async def test_plan_run_rejects_model_write_and_finishes_with_markdown_plan(
    monkeypatch,
    tmp_path: Path,
):
    init_database()
    captured_messages: list[dict] = []

    class PlanClient:
        def __init__(self, _profile):
            self.responses = [
                {
                    "content": "尝试修改。",
                    "tool_calls": [
                        {
                            "id": "forbidden-edit",
                            "function": {
                                "name": "edit_file",
                                "arguments": (
                                    '{"operation":"create","path":"forbidden.txt",'
                                    '"new_text":"changed"}'
                                ),
                            },
                        }
                    ],
                },
                {
                    "content": (
                        "# 实施计划\n\n## 目标与现状\n调查完成。\n\n"
                        "## 影响范围\n后端。\n\n## 实施顺序\n1. 修改。\n\n"
                        "## 接口或迁移\n无。\n\n## 测试验收\n运行测试。\n\n"
                        "## 未决问题\n无。"
                    ),
                    "tool_calls": [],
                },
            ]

        async def tool_decision_with_usage(self, messages, _tools, **_kwargs):
            captured_messages[:] = messages
            return self.responses.pop(0), {
                "input_tokens": 20,
                "output_tokens": 10,
            }

    monkeypatch.setattr(
        "app.features.chat.runs.service.ModelClient",
        PlanClient,
    )
    workspace = Workspace.open(str(tmp_path))
    with SessionLocal.begin() as session:
        profile = session.scalar(
            select(ModelProfile).where(
                ModelProfile.kind == "chat",
                ModelProfile.is_enabled.is_(True),
            )
        )
        project = Project(
            name=f"plan-run-{tmp_path.name}",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add(project)
        session.flush()
        conversation = Conversation(
            project_id=project.id,
            chat_profile_id=profile.id,
            agent_mode="plan",
        )
        session.add(conversation)
        session.flush()
        initialize_conversation_context(session, conversation)
        run = create_conversation_run(
            session,
            conversation,
            RunCreate(content="调查并规划", agent_mode="plan"),
        )
        run_id = run.id

    await process_chat_run(run_id)

    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id)
        execution = session.scalar(
            select(ToolExecution).where(
                ToolExecution.run_id == run_id,
                ToolExecution.call_id == "forbidden-edit",
            )
        )
        patch_count = session.scalar(
            select(func.count(WorkspacePatch.id)).where(
                WorkspacePatch.run_id == run_id
            )
        )
    assert run.status == "succeeded"
    assert run.agent_mode == "plan"
    assert assistant.content.startswith("# 实施计划")
    assert execution.status == "error"
    assert execution.error_code == "POLICY_DENIED"
    assert patch_count == 0
    assert not (tmp_path / "forbidden.txt").exists()
    assert any(
        message["role"] == "system"
        and str(message["content"]).startswith("AgentMode=plan")
        for message in captured_messages
    )


def test_plan_mode_and_runtime_configuration_keep_the_stable_prefix():
    first = {"role": "system", "content": BASE_PROMPT}
    disabled = ToolRegistry(network_tools(RunNetworkSnapshot())).definitions()
    enabled = ToolRegistry(
        network_tools(
            RunNetworkSnapshot(
                enabled=True,
                search_enabled=True,
                fetch_enabled=True,
                provider_enabled=True,
                provider_configured=True,
                credential_ref="configured",
            )
        )
    ).definitions()
    default_messages = [first, agent_mode_message("default")]
    plan_messages = [first, agent_mode_message("plan")]

    assert disabled == enabled
    expected = stable_prefix_hash(default_messages, disabled)
    assert expected == stable_prefix_hash(
        plan_messages,
        enabled,
    )
    for runtime_state in (
        "model=local; inference_parallelism=1",
        "model=remote; run_parallelism=4",
        "permission_mode=ask",
        "permission_mode=auto",
        "web=disabled",
        "web=enabled",
    ):
        assert expected == stable_prefix_hash(
            [
                first,
                agent_mode_message("plan"),
                {"role": "system", "content": runtime_state},
            ],
            enabled,
        )
    assert agent_mode_message("plan")["content"].startswith("AgentMode=plan")
    assert "测试验收" in agent_mode_message("plan")["content"]


def test_protocol_v4_workspace_and_web_prefix_is_a_canonical_snapshot(tmp_path):
    definitions = ToolRegistry(
        [
            *chat_workspace_tools(Workspace.open(str(tmp_path))),
            *network_tools(RunNetworkSnapshot()),
        ]
    ).definitions()

    assert [item["function"]["name"] for item in definitions] == [
        "edit_file",
        "find_files",
        "git_diff",
        "inspect_repository",
        "read_file",
        "read_tool_output",
        "search_code",
        "shell",
        "task_cancel",
        "task_status",
        "web_fetch",
        "web_search",
    ]
    assert stable_prefix_hash(
        [{"role": "system", "content": f"{BASE_PROMPT}\n\n{EVIDENCE_PROMPT}"}],
        definitions,
    ) == "1c235f89a6f85a6859d87ca9258ba3700debdf77df7d1bd50ca79429cff2404e"
