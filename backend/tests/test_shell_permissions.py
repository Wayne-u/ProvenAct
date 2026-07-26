import os
import shutil
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict, Field

from app.features.projects.shell_policy import (
    ShellPolicyDocument,
    default_shell_policy,
    policy_hash,
)
from app.features.tools.shell_permission import ShellPermissionPolicy
from app.features.skills.tools import RunSkillScriptInput
from app.features.tools.workspace_tools import chat_workspace_tools
from app.runtime.tools.contracts import ToolContext, ToolRegistry, ToolResult, ToolSpec
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.workspace.paths import Workspace


pytestmark = pytest.mark.skipif(
    os.name != "nt" or shutil.which("pwsh") is None,
    reason="PowerShell 7 shell is Windows-only",
)


class ShellInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: str = Field(min_length=1)
    cwd: str = "."
    timeout_seconds: int = 120


async def _handler(_context, _value):
    return ToolResult({}, "done")


def _runtime(
    workspace: Workspace,
    policy: ShellPolicyDocument,
    grants: dict[str, tuple[str, ...]] | None = None,
) -> ToolRuntime:
    spec = ToolSpec("shell", "Shell", "", ShellInput, _handler, lambda _: [])
    return ToolRuntime(
        ToolRegistry([spec]),
        policy=ShellPermissionPolicy(
            workspace,
            policy,
            policy_hash(policy),
            grants,
        ),
    )


async def _decision(runtime: ToolRuntime, command: str):
    prepared = runtime.prepare("shell", {"command": command})
    return (await runtime.preflight(ToolContext("run"), [("call", prepared)]))["call"]


@pytest.mark.asyncio
async def test_default_policy_allows_project_command_and_snapshots_plan(tmp_path: Path):
    runtime = _runtime(Workspace.open(str(tmp_path)), default_shell_policy())

    decision = await _decision(runtime, "Write-Output '你好'")

    assert decision.action == "allow"
    assert decision.execution_context["shell_plan"]["command"] == "Write-Output '你好'"
    assert len(decision.execution_context["policy_hash"]) == 64


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "pip install python-pptx",
        "pip --quiet install python-pptx",
        "python -m pip install python-pptx",
        "python -m pip --quiet install python-pptx",
        "py -3 -m pip install python-pptx",
        "npm install",
        "npm --silent install",
        "npm i marked",
    ],
)
async def test_package_install_always_requires_once_approval(
    tmp_path: Path,
    command: str,
):
    runtime = _runtime(Workspace.open(str(tmp_path)), default_shell_policy())

    decision = await _decision(runtime, command)

    assert decision.action == "approval"
    request = next(
        item for item in decision.requests if item.permission == "environment_modify"
    )
    assert request.risk_types == ("environment_mutation",)
    assert request.always_patterns == ()


@pytest.mark.asyncio
async def test_skill_script_execution_always_requires_once_approval(tmp_path: Path):
    workspace = Workspace.open(str(tmp_path))
    spec = ToolSpec(
        "run_skill_script",
        "运行 Skill 脚本",
        "",
        RunSkillScriptInput,
        _handler,
        lambda _: [],
    )
    runtime = ToolRuntime(
        ToolRegistry([spec]),
        policy=ShellPermissionPolicy(
            workspace,
            default_shell_policy(),
            policy_hash(default_shell_policy()),
        ),
    )
    prepared = runtime.prepare(
        "run_skill_script",
        {
            "path": "@skill/scripts/read.py",
            "arguments": ["@workspace/input.docx"],
        },
    )

    decision = (
        await runtime.preflight(ToolContext("run"), [("call", prepared)])
    )["call"]

    assert decision.action == "approval"
    request = next(
        item for item in decision.requests if item.permission == "skill_script_execute"
    )
    assert request.risk_types == ("skill_script_execution",)
    assert request.always_patterns == ()


@pytest.mark.asyncio
async def test_project_content_value_does_not_request_external_path_approval(tmp_path: Path):
    runtime = _runtime(Workspace.open(str(tmp_path)), default_shell_policy())

    decision = await _decision(
        runtime,
        'Set-Content -Path src/main.cpp -Value "// test placeholder"',
    )

    assert decision.action == "allow"
    assert decision.requests == ()


@pytest.mark.asyncio
async def test_inline_interpreter_source_only_requests_opaque_execution(tmp_path: Path):
    runtime = _runtime(Workspace.open(str(tmp_path)), default_shell_policy())

    decision = await _decision(
        runtime,
        """python -c "print('D:/ << source / FAIL /')"
""",
    )

    assert decision.action == "approval"
    assert len(decision.requests) == 1
    assert decision.requests[0].risk_types == ("opaque_execution",)
    assert decision.requests[0].targets == ()


@pytest.mark.asyncio
async def test_static_control_flow_is_auto_reviewed_without_bypassing_ask_rule(
    tmp_path: Path,
):
    workspace = Workspace.open(str(tmp_path))
    command = "if (Test-Path generated.txt) { Remove-Item generated.txt }"
    allowed = await _decision(_runtime(workspace, default_shell_policy()), command)
    ask_policy = ShellPolicyDocument.model_validate(
        {
            "version": 2,
            "permission": {
                "shell": [
                    {"pattern": "*", "action": "allow"},
                    {"pattern": "Remove-Item *", "action": "ask"},
                ],
                "external_directory_read": [{"pattern": "*", "action": "ask"}],
                "external_directory_write": [{"pattern": "*", "action": "ask"}],
                "doom_loop": "ask",
            },
        }
    )
    pending = await _decision(_runtime(workspace, ask_policy), command)

    assert allowed.action == "allow"
    assert all(
        item["review_reasons"] == ["control_flow"] and item["opaque"] is False
        for item in allowed.execution_context["shell_plan"]["commands"]
    )
    assert pending.action == "approval"
    request = pending.requests[0]
    assert request.risk_types == ("shell_rule",)
    assert request.details["review_reasons"] == ["control_flow"]


@pytest.mark.asyncio
async def test_auto_review_keeps_external_path_approval(tmp_path: Path):
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    runtime = _runtime(Workspace.open(str(root)), default_shell_policy())

    decision = await _decision(
        runtime,
        "$target = '..\\outside.txt'; if (Test-Path $target) { Get-Content $target }",
    )

    assert decision.action == "approval"
    assert {request.permission for request in decision.requests} == {"external_directory_read"}
    commands = decision.execution_context["shell_plan"]["commands"]
    assert all(command["review_reasons"] == ["control_flow"] for command in commands)
    assert all(command["opaque"] is False for command in commands)


@pytest.mark.asyncio
async def test_windows_dialect_error_is_a_correctable_denial(tmp_path: Path):
    runtime = _runtime(Workspace.open(str(tmp_path)), default_shell_policy())

    decision = await _decision(runtime, "Get-Content /dev/null")

    assert decision.action == "deny"
    assert "/dev/null" in decision.reason
    assert decision.requests == ()


@pytest.mark.asyncio
async def test_external_path_and_shell_ask_form_one_permission_bundle(tmp_path: Path):
    root = tmp_path / "workspace"
    root.mkdir()
    (tmp_path / "outside.txt").write_text("outside", encoding="utf-8")
    policy = ShellPolicyDocument.model_validate(
        {
            "version": 2,
            "permission": {
                "shell": [{"pattern": "*", "action": "ask"}],
                "external_directory_read": [{"pattern": "*", "action": "ask"}],
                "external_directory_write": [{"pattern": "*", "action": "ask"}],
                "doom_loop": "ask",
            },
        }
    )

    decision = await _decision(
        _runtime(Workspace.open(str(root)), policy),
        "Get-Content ..\\outside.txt",
    )

    assert decision.action == "approval"
    assert {request.permission for request in decision.requests} == {
        "shell",
        "external_directory_read",
    }
    assert len(decision.execution_context["shell_plan"]["plan_sha256"]) == 64


@pytest.mark.asyncio
async def test_external_read_and_write_use_distinct_permissions(tmp_path: Path):
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    policy = ShellPolicyDocument.model_validate(
        {
            "version": 2,
            "permission": {
                "shell": [{"pattern": "*", "action": "allow"}],
                "external_directory_read": [{"pattern": "*", "action": "allow"}],
                "external_directory_write": [{"pattern": "*", "action": "ask"}],
                "doom_loop": "ask",
            },
        }
    )
    runtime = _runtime(Workspace.open(str(root)), policy)

    reading = await _decision(runtime, "Get-Content ..\\outside.txt")
    writing = await _decision(runtime, "Set-Content ..\\outside.txt changed")

    assert reading.action == "allow"
    request = writing.requests[0]
    assert writing.action == "approval"
    assert request.permission == "external_directory_write"
    assert request.details["write"] is True


@pytest.mark.asyncio
async def test_last_deny_rule_and_hard_denials_cannot_be_granted(tmp_path: Path):
    root = tmp_path / "workspace"
    root.mkdir()
    (tmp_path / ".env").write_text("TOKEN=value", encoding="utf-8")
    policy = ShellPolicyDocument.model_validate(
        {
            "version": 2,
            "permission": {
                "shell": [
                    {"pattern": "*", "action": "allow"},
                    {"pattern": "Remove-Item *", "action": "deny"},
                ],
                "external_directory_read": [{"pattern": "*", "action": "allow"}],
                "external_directory_write": [{"pattern": "*", "action": "allow"}],
                "doom_loop": "ask",
            },
        }
    )
    runtime = _runtime(
        Workspace.open(str(root)),
        policy,
        {
            "shell": ("*",),
            "external_directory_read": ("*",),
            "external_directory_write": ("*",),
        },
    )

    denied_rule = await _decision(runtime, "Remove-Item generated.txt")
    sensitive = await _decision(runtime, "Get-Content ..\\.env")
    credential = await _decision(runtime, "curl --api-key secret https://example.test")

    assert denied_rule.action == sensitive.action == credential.action == "deny"


@pytest.mark.asyncio
async def test_opaque_execution_only_supports_once_approval(tmp_path: Path):
    runtime = _runtime(Workspace.open(str(tmp_path)), default_shell_policy())

    decision = await _decision(runtime, "$command = 'Get-Item'; & $command README.md")

    request = next(item for item in decision.requests if item.permission == "shell")
    assert decision.action == "approval"
    assert request.risk_types == ("opaque_execution",)
    assert request.always_patterns == ()


@pytest.mark.asyncio
async def test_policy_file_is_readable_but_direct_write_is_denied(tmp_path: Path):
    control = tmp_path / ".my-rag"
    control.mkdir()
    (control / "permissions.json").write_text("{}", encoding="utf-8")
    runtime = _runtime(Workspace.open(str(tmp_path)), default_shell_policy())

    reading = await _decision(runtime, "Get-Content .my-rag\\permissions.json")
    writing = await _decision(
        runtime,
        "Set-Content .my-rag\\permissions.json '{}'",
    )

    assert reading.action == "allow"
    assert writing.action == "deny"


@pytest.mark.asyncio
async def test_conversation_grant_satisfies_ask_without_overriding_deny(tmp_path: Path):
    policy = ShellPolicyDocument.model_validate(
        {
            "version": 2,
            "permission": {
                "shell": [{"pattern": "*", "action": "ask"}],
                "external_directory_read": [{"pattern": "*", "action": "ask"}],
                "external_directory_write": [{"pattern": "*", "action": "ask"}],
                "doom_loop": "ask",
            },
        }
    )
    workspace = Workspace.open(str(tmp_path))
    pending = await _decision(_runtime(workspace, policy), "python demo.py")
    patterns = next(
        request.always_patterns for request in pending.requests if request.permission == "shell"
    )

    allowed = await _decision(
        _runtime(workspace, policy, {"shell": patterns}),
        "python demo.py",
    )

    assert allowed.action == "allow"


@pytest.mark.asyncio
async def test_code_tools_require_external_path_approval_and_accept_grant(
    tmp_path: Path,
):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside" / "module.py"
    root.mkdir()
    outside.parent.mkdir()
    outside.write_text("value = 1\n", encoding="utf-8")
    workspace = Workspace.open(str(root))
    policy = default_shell_policy()

    def runtime(grants=None):
        return ToolRuntime(
            ToolRegistry(chat_workspace_tools(workspace, shell_enabled=False)),
            policy=ShellPermissionPolicy(
                workspace,
                policy,
                policy_hash(policy),
                grants,
            ),
        )

    prepared = runtime().prepare("read_file", {"path": str(outside)})
    pending = (
        await runtime().preflight(
            ToolContext("external-read"),
            [("call", prepared)],
        )
    )["call"]
    request = pending.requests[0]
    allowed = (
        await runtime({request.permission: request.always_patterns}).preflight(
            ToolContext("external-read"),
            [("call", prepared)],
        )
    )["call"]

    assert pending.action == "approval"
    assert request.permission == "external_directory_read"
    assert request.targets == (outside.resolve().as_posix(),)
    assert request.always_patterns == (outside.resolve().as_posix(),)
    assert allowed.action == "allow"


@pytest.mark.asyncio
async def test_code_tool_external_write_uses_write_permission(tmp_path: Path):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside" / "created.py"
    root.mkdir()
    outside.parent.mkdir()
    workspace = Workspace.open(str(root))
    policy = default_shell_policy()
    runtime = ToolRuntime(
        ToolRegistry(chat_workspace_tools(workspace, shell_enabled=False)),
        policy=ShellPermissionPolicy(workspace, policy, policy_hash(policy)),
    )
    prepared = runtime.prepare(
        "edit_file",
        {
            "operation": "create",
            "path": str(outside),
            "old_text": "",
            "new_text": "value = 1\n",
            "sha256": "",
        },
    )

    decision = (
        await runtime.preflight(
            ToolContext("external-write"),
            [("call", prepared)],
        )
    )["call"]

    assert decision.action == "approval"
    assert decision.requests[0].permission == "external_directory_write"
    assert decision.execution_context["external_paths"][0]["write"] is True


@pytest.mark.asyncio
async def test_external_shell_cwd_requires_path_approval(tmp_path: Path):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    workspace = Workspace.open(str(root))
    runtime = _runtime(workspace, default_shell_policy())
    prepared = runtime.prepare(
        "shell",
        {"command": "Get-Location", "cwd": str(outside)},
    )

    decision = (
        await runtime.preflight(
            ToolContext("external-cwd"),
            [("call", prepared)],
        )
    )["call"]
    request = decision.requests[0]

    assert decision.action == "approval"
    assert request.permission == "external_directory_read"
    assert request.targets == (outside.resolve().as_posix(),)
    assert request.always_patterns == (
        outside.resolve().as_posix(),
        f"{outside.resolve().as_posix()}/*",
    )
