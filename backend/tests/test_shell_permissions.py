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
from app.runtime.tools.permission_mode import PermissionMode, doom_loop_action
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


class WebInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str


async def _handler(_context, _value):
    return ToolResult({}, "done")


def _runtime(
    workspace: Workspace,
    policy: ShellPolicyDocument,
    grants: dict[str, tuple[str, ...]] | None = None,
    permission_mode: PermissionMode = "auto",
) -> ToolRuntime:
    spec = ToolSpec("shell", "Shell", "", ShellInput, _handler, lambda _: [])
    return ToolRuntime(
        ToolRegistry([spec]),
        policy=ShellPermissionPolicy(
            workspace,
            policy,
            policy_hash(policy),
            grants,
            permission_mode,
        ),
    )


async def _decision(runtime: ToolRuntime, command: str):
    prepared = runtime.prepare("shell", {"command": command})
    return (await runtime.preflight(ToolContext("run"), [("call", prepared)]))["call"]


@pytest.mark.asyncio
@pytest.mark.parametrize("permission_mode", ["ask", "auto", "full_access"])
async def test_permission_modes_allow_safe_project_command_and_snapshot_plan(
    tmp_path: Path,
    permission_mode: PermissionMode,
):
    runtime = _runtime(
        Workspace.open(str(tmp_path)),
        default_shell_policy(),
        permission_mode=permission_mode,
    )

    decision = await _decision(runtime, "Write-Output '你好'")

    assert decision.action == "allow"
    assert decision.execution_context["shell_plan"]["command"] == "Write-Output '你好'"
    assert len(decision.execution_context["policy_hash"]) == 64


@pytest.mark.parametrize(
    ("permission_mode", "expected"),
    [("ask", "ask"), ("auto", "deny"), ("full_access", "allow")],
)
def test_permission_mode_controls_doom_loop(
    permission_mode: PermissionMode,
    expected: str,
):
    assert doom_loop_action(permission_mode, "ask") == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("permission_mode", "expected"),
    [("ask", "approval"), ("auto", "allow"), ("full_access", "allow")],
)
async def test_permission_mode_controls_network_tools(
    tmp_path: Path,
    permission_mode: PermissionMode,
    expected: str,
):
    workspace = Workspace.open(str(tmp_path))
    spec = ToolSpec(
        "web_search",
        "联网搜索",
        "",
        WebInput,
        _handler,
        lambda _: [],
        capabilities=frozenset({"network_read"}),
    )
    policy = default_shell_policy()
    runtime = ToolRuntime(
        ToolRegistry([spec]),
        policy=ShellPermissionPolicy(
            workspace,
            policy,
            policy_hash(policy),
            permission_mode=permission_mode,
        ),
    )
    prepared = runtime.prepare("web_search", {"query": "permission modes"})

    decision = (
        await runtime.preflight(ToolContext("network"), [("call", prepared)])
    )["call"]

    assert decision.action == expected
    if expected == "approval":
        assert decision.requests[0].permission == "network_access"
        assert decision.requests[0].always_patterns == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("permission_mode", "expected"),
    [("ask", "approval"), ("auto", "allow"), ("full_access", "allow")],
)
async def test_permission_mode_controls_shell_network_commands(
    tmp_path: Path,
    permission_mode: PermissionMode,
    expected: str,
):
    runtime = _runtime(
        Workspace.open(str(tmp_path)),
        default_shell_policy(),
        permission_mode=permission_mode,
    )

    decision = await _decision(runtime, "Invoke-WebRequest https://example.com")

    assert decision.action == expected
    if expected == "approval":
        assert {request.permission for request in decision.requests} == {
            "network_access"
        }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("permission_mode", "command", "expected"),
    [
        ("ask", "npm install", "approval"),
        ("auto", "npm install", "allow"),
        ("auto", "pip install python-pptx", "approval"),
        ("full_access", "pip install python-pptx", "allow"),
    ],
)
async def test_permission_mode_controls_package_environment_changes(
    tmp_path: Path,
    permission_mode: PermissionMode,
    command: str,
    expected: str,
):
    runtime = _runtime(
        Workspace.open(str(tmp_path)),
        default_shell_policy(),
        permission_mode=permission_mode,
    )

    decision = await _decision(runtime, command)

    assert decision.action == expected
    if expected == "approval":
        request = next(
            item for item in decision.requests if item.permission == "environment_modify"
        )
        assert request.risk_types == ("environment_mutation",)
        assert request.always_patterns == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("permission_mode", "expected"),
    [("ask", "approval"), ("auto", "allow"), ("full_access", "allow")],
)
async def test_permission_mode_controls_skill_script_execution(
    tmp_path: Path,
    permission_mode: PermissionMode,
    expected: str,
):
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
            permission_mode=permission_mode,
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

    assert decision.action == expected
    if expected == "approval":
        request = next(
            item for item in decision.requests if item.permission == "skill_script_execute"
        )
        assert request.risk_types == ("skill_script_execution",)
        assert request.always_patterns == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("permission_mode", ["ask", "auto", "full_access"])
async def test_permission_modes_allow_project_file_write(
    tmp_path: Path,
    permission_mode: PermissionMode,
):
    runtime = _runtime(
        Workspace.open(str(tmp_path)),
        default_shell_policy(),
        permission_mode=permission_mode,
    )

    decision = await _decision(
        runtime,
        'Set-Content -Path src/main.cpp -Value "// test placeholder"',
    )

    assert decision.action == "allow"
    assert decision.requests == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("permission_mode", "expected"),
    [("ask", "approval"), ("auto", "approval"), ("full_access", "allow")],
)
async def test_permission_mode_controls_opaque_execution(
    tmp_path: Path,
    permission_mode: PermissionMode,
    expected: str,
):
    runtime = _runtime(
        Workspace.open(str(tmp_path)),
        default_shell_policy(),
        permission_mode=permission_mode,
    )

    decision = await _decision(
        runtime,
        """python -c "print('D:/ << source / FAIL /')"
""",
    )

    assert decision.action == expected
    if expected == "approval":
        assert len(decision.requests) == 1
        assert decision.requests[0].risk_types == ("opaque_execution",)
        assert decision.requests[0].targets == ()
        assert decision.requests[0].always_patterns == ()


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
@pytest.mark.parametrize("permission_mode", ["ask", "auto", "full_access"])
async def test_permission_modes_allow_non_sensitive_external_read(
    tmp_path: Path,
    permission_mode: PermissionMode,
):
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    runtime = _runtime(
        Workspace.open(str(root)),
        default_shell_policy(),
        permission_mode=permission_mode,
    )

    decision = await _decision(
        runtime,
        "$target = '..\\outside.txt'; if (Test-Path $target) { Get-Content $target }",
    )

    assert decision.action == "allow"
    assert decision.requests == ()
    commands = decision.execution_context["shell_plan"]["commands"]
    assert all(command["review_reasons"] == ["control_flow"] for command in commands)
    assert all(command["opaque"] is False for command in commands)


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
@pytest.mark.parametrize("permission_mode", ["ask", "auto", "full_access"])
async def test_permission_modes_cannot_override_rules_or_hard_denials(
    tmp_path: Path,
    permission_mode: PermissionMode,
):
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
        permission_mode,
    )

    denied_rule = await _decision(runtime, "Remove-Item generated.txt")
    sensitive = await _decision(runtime, "Get-Content ..\\.env")
    credential = await _decision(runtime, "curl --api-key secret https://example.test")

    assert denied_rule.action == sensitive.action == credential.action == "deny"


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
@pytest.mark.parametrize("permission_mode", ["ask", "auto", "full_access"])
async def test_code_tools_allow_non_sensitive_external_read(
    tmp_path: Path,
    permission_mode: PermissionMode,
):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside" / "module.py"
    root.mkdir()
    outside.parent.mkdir()
    outside.write_text("value = 1\n", encoding="utf-8")
    workspace = Workspace.open(str(root))
    policy = default_shell_policy()

    runtime = ToolRuntime(
        ToolRegistry(chat_workspace_tools(workspace, shell_enabled=False)),
        policy=ShellPermissionPolicy(
            workspace,
            policy,
            policy_hash(policy),
            permission_mode=permission_mode,
        ),
    )

    prepared = runtime.prepare("read_file", {"path": str(outside)})
    decision = (
        await runtime.preflight(
            ToolContext("external-read"),
            [("call", prepared)],
        )
    )["call"]

    assert decision.action == "allow"
    assert decision.execution_context["external_paths"][0]["resolved"] == (
        outside.resolve().as_posix()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("permission_mode", "expected"),
    [("ask", "approval"), ("auto", "approval"), ("full_access", "allow")],
)
async def test_permission_mode_controls_code_tool_external_write(
    tmp_path: Path,
    permission_mode: PermissionMode,
    expected: str,
):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside" / "created.py"
    root.mkdir()
    outside.parent.mkdir()
    workspace = Workspace.open(str(root))
    policy = default_shell_policy()
    runtime = ToolRuntime(
        ToolRegistry(chat_workspace_tools(workspace, shell_enabled=False)),
        policy=ShellPermissionPolicy(
            workspace,
            policy,
            policy_hash(policy),
            permission_mode=permission_mode,
        ),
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

    assert decision.action == expected
    assert decision.execution_context["external_paths"][0]["write"] is True
    if expected == "approval":
        assert decision.requests[0].permission == "external_directory_write"


@pytest.mark.asyncio
@pytest.mark.parametrize("permission_mode", ["ask", "auto", "full_access"])
async def test_permission_modes_allow_external_shell_cwd_read(
    tmp_path: Path,
    permission_mode: PermissionMode,
):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    workspace = Workspace.open(str(root))
    runtime = _runtime(
        workspace,
        default_shell_policy(),
        permission_mode=permission_mode,
    )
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
    assert decision.action == "allow"
    assert decision.execution_context["external_paths"][0]["resolved"] == (
        outside.resolve().as_posix()
    )
