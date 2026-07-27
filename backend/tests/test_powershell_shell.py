import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.features.projects.shell_policy import default_shell_policy, policy_hash
from app.features.tools.shell import shell_tool
from app.features.tools.shell_permission import ShellPermissionPolicy
from app.runtime.execution.powershell_analyzer import (
    PowerShellAnalyzer,
    ShellAnalysisError,
    verify_shell_plan,
)
from app.runtime.execution.powershell_parser import PARSER_SCRIPT
from app.runtime.execution.shell_executor import PowerShellExecutor
from app.runtime.execution.shell_output import ShellOutputCapture
from app.runtime.tools.artifacts import delete_run_artifacts
from app.runtime.tools.contracts import ToolContext, ToolRegistry
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.workspace.paths import Workspace


pytestmark = pytest.mark.skipif(
    os.name != "nt" or shutil.which("pwsh") is None,
    reason="PowerShell 7 shell is Windows-only",
)


@pytest.mark.asyncio
async def test_powershell_analyzer_tracks_commands_cwd_paths_and_redirections(tmp_path: Path):
    root = tmp_path / "workspace"
    sub = root / "sub"
    sub.mkdir(parents=True)
    (sub / "input.txt").write_text("input", encoding="utf-8")
    (root / "script.py").write_text("print('ok')", encoding="utf-8")
    workspace = Workspace.open(str(root))

    plan = await PowerShellAnalyzer().analyze(
        workspace,
        "Set-Location sub; Get-Content input.txt; python ..\\script.py > result.txt",
    )

    assert [command.name for command in plan.commands] == [
        "Set-Location",
        "Get-Content",
        "python",
    ]
    assert [command.cwd for command in plan.commands] == [".", "sub", "sub"]
    assert plan.commands[-1].redirections == ["> result.txt"]
    assert [connector.kind for connector in plan.connectors] == ["Semi", "Semi"]
    assert any(path.resolved.endswith("/sub/result.txt") and path.write for path in plan.paths)
    assert Path(plan.shell_path).name.casefold() == "pwsh.exe"
    detected_version = subprocess.run(
        [
            plan.shell_path,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$PSVersionTable.PSVersion.ToString()",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert plan.shell_version == detected_version
    assert plan.opaque is False
    assert verify_shell_plan(plan)


@pytest.mark.asyncio
async def test_powershell_analyzer_does_not_treat_flags_or_content_values_as_paths(
    tmp_path: Path,
):
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(
        workspace,
        'cmd.exe /c "where cmake 2>nul"; '
        'Set-Content -Path src/main.cpp -Value "// test placeholder"',
    )

    assert plan.commands[0].opaque is True
    assert [(path.raw, path.write) for path in plan.paths] == [("src/main.cpp", True)]


@pytest.mark.asyncio
async def test_powershell_analyzer_keeps_interpreter_source_out_of_path_targets(
    tmp_path: Path,
):
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(
        workspace,
        """python -c "print('D:/ << source / FAIL /')"
""",
    )

    assert plan.opaque is True
    assert plan.paths == []


@pytest.mark.asyncio
async def test_powershell_analyzer_marks_dynamic_and_rejects_invalid_syntax(tmp_path: Path):
    workspace = Workspace.open(str(tmp_path))
    dynamic = await PowerShellAnalyzer().analyze(
        workspace,
        "$command = 'Get-Item'; & $command README.md",
    )
    expression = await PowerShellAnalyzer().analyze(
        workspace,
        "Invoke-Expression 'Get-Item README.md'",
    )

    assert dynamic.opaque is True
    assert expression.opaque is True
    assert dynamic.always_patterns == []
    with pytest.raises(ShellAnalysisError, match="语法无效"):
        await PowerShellAnalyzer().analyze(workspace, "if (")


@pytest.mark.asyncio
async def test_powershell_analyzer_uses_utf8_under_legacy_console_code_page(
    tmp_path: Path,
    monkeypatch,
):
    workspace = Workspace.open(str(tmp_path))
    legacy_console = (
        "[Console]::InputEncoding=[Text.Encoding]::GetEncoding(936)\n"
        "[Console]::OutputEncoding=[Text.Encoding]::GetEncoding(936)\n"
    )
    monkeypatch.setattr(
        "app.runtime.execution.powershell_analyzer.PARSER_SCRIPT",
        legacy_console + PARSER_SCRIPT,
    )
    commands = [
        'Test-Path "C:\\Users\\Wayne\\Desktop\\简历\\周立为-简历-最新.docx"',
        (
            "$p = [Environment]::GetFolderPath('Desktop') + '\\简历'; "
            "Get-ChildItem $p -Filter '*.docx' | "
            "Select-Object Name, Length, LastWriteTime"
        ),
        (
            "$desk = [Environment]::GetFolderPath('Desktop'); "
            "$dir = Join-Path $desk '简历'; "
            "if (Test-Path $dir) { "
            "Get-ChildItem $dir -Filter '*.docx' "
            "} else { 'Directory not found' }"
        ),
    ]

    plans = [
        await PowerShellAnalyzer().analyze(workspace, command)
        for command in commands
    ]

    assert [plan.commands[-1].name for plan in plans] == [
        "Test-Path",
        "Select-Object",
        "Get-ChildItem",
    ]
    assert plans[0].commands[0].arguments == [
        "C:\\Users\\Wayne\\Desktop\\简历\\周立为-简历-最新.docx"
    ]


@pytest.mark.asyncio
async def test_powershell_analyzer_auto_reviews_static_control_flow_and_constants(
    tmp_path: Path,
):
    workspace = Workspace.open(str(tmp_path))
    reviewed = await PowerShellAnalyzer().analyze(
        workspace,
        "$pattern = 'cache'; if (Test-Path backend) { rg -n $pattern backend }",
    )
    conditional_assignment = await PowerShellAnalyzer().analyze(
        workspace,
        "if ($true) { $pattern = 'cache' }; rg -n $pattern backend",
    )
    late_assignment = await PowerShellAnalyzer().analyze(
        workspace,
        "rg -n $pattern backend; $pattern = 'cache'",
    )

    assert reviewed.commands[-1].arguments == ["-n", "cache", "backend"]
    assert all(command.auto_reviewed for command in reviewed.commands)
    assert all(command.review_reasons == ["control_flow"] for command in reviewed.commands)
    assert reviewed.opaque is False
    assert conditional_assignment.commands[-1].opaque is True
    assert conditional_assignment.commands[-1].review_reasons == ["dynamic_argument"]
    assert late_assignment.commands[0].opaque is True
    assert late_assignment.commands[0].arguments[1] == "$pattern"
    legacy_payload = reviewed.model_dump(mode="json")
    for command in legacy_payload["commands"]:
        command.pop("review_reasons")
    restored = type(reviewed).model_validate(legacy_payload)
    assert verify_shell_plan(restored)


@pytest.mark.asyncio
async def test_powershell_analyzer_records_pipeline_and_rejects_background(tmp_path: Path):
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(
        workspace,
        "Get-ChildItem | Select-Object Name && Write-Output done",
    )

    assert [item.kind for item in plan.connectors] == ["Pipe", "AndAnd"]
    assert all(item.end > item.start for item in plan.connectors)
    with pytest.raises(ShellAnalysisError, match="后台运算符"):
        await PowerShellAnalyzer().analyze(workspace, "Start-Sleep 2 &")


@pytest.mark.asyncio
async def test_safe_select_calculated_property_is_not_opaque(tmp_path: Path):
    output = tmp_path / "simulation" / "output"
    output.mkdir(parents=True)
    (output / "result.bin").write_bytes(b"data")
    workspace = Workspace.open(str(tmp_path))
    command = (
        "Get-ChildItem simulation/output | Select-Object Name, "
        "@{N='Size(KB)';E={[math]::Round($_.Length/1KB,1)}}"
    )

    plan = await PowerShellAnalyzer().analyze(workspace, command)
    policy = default_shell_policy()
    runtime = ToolRuntime(
        ToolRegistry([shell_tool(workspace)]),
        policy=ShellPermissionPolicy(workspace, policy, policy_hash(policy)),
    )
    prepared = runtime.prepare("shell", {"command": command})
    decision = (
        await runtime.preflight(
            ToolContext("safe-select"),
            [("call", prepared)],
        )
    )["call"]

    assert plan.opaque is False
    assert all(not item.opaque for item in plan.commands)
    assert decision.action == "allow"

    unsafe = await PowerShellAnalyzer().analyze(
        workspace,
        "Get-ChildItem simulation/output | "
        "Select-Object @{N='Removed';E={Remove-Item $_.FullName}}",
    )
    assert unsafe.opaque is True


@pytest.mark.asyncio
async def test_safe_where_object_filter_does_not_require_approval(tmp_path: Path):
    (tmp_path / "output").mkdir()
    workspace = Workspace.open(str(tmp_path))
    command = (
        "Get-ChildItem -Recurse -Name -Exclude __pycache__ | "
        'Where-Object { $_ -notlike "*__pycache__*" }'
    )
    policy = default_shell_policy()
    runtime = ToolRuntime(
        ToolRegistry([shell_tool(workspace)]),
        policy=ShellPermissionPolicy(workspace, policy, policy_hash(policy)),
    )

    plan = await PowerShellAnalyzer().analyze(workspace, command)
    prepared = runtime.prepare("shell", {"command": command})
    decision = (
        await runtime.preflight(
            ToolContext("safe-where"),
            [("call", prepared)],
        )
    )["call"]
    dynamic = await PowerShellAnalyzer().analyze(
        workspace,
        'Get-ChildItem | Where-Object { $_.Name -like "$env:TEMP*" }',
    )

    assert plan.opaque is False
    assert decision.action == "allow"
    assert dynamic.opaque is True


@pytest.mark.asyncio
async def test_powershell_analyzer_accepts_safe_constants_null_and_build_paths(
    tmp_path: Path,
):
    source = tmp_path / "imbe_codec"
    source.mkdir()
    (source / "CMakeLists.txt").write_text("project(sample)\n", encoding="utf-8")
    workspace = Workspace.open(str(tmp_path))

    plan = await PowerShellAnalyzer().analyze(
        workspace,
        "cmake -S imbe_codec -B imbe_codec/build; "
        "Get-ChildItem *.bin 2>$null | Select-Object FullName, Length",
    )
    merged = await PowerShellAnalyzer().analyze(
        workspace,
        "python -m pytest -q 2>&1",
    )

    assert plan.opaque is False
    build = next(path for path in plan.paths if path.raw == "imbe_codec/build")
    assert build.external is False
    assert build.sensitive is False
    assert build.write is True
    assert not any(path.raw == "$null" for path in plan.paths)
    assert merged.opaque is False
    assert merged.commands[0].redirections == ["2>&1"]


@pytest.mark.asyncio
async def test_powershell_analyzer_rejects_unix_dialect_paths_without_a_plan(
    tmp_path: Path,
):
    workspace = Workspace.open(str(tmp_path))

    with pytest.raises(ShellAnalysisError, match="Unix 路径"):
        await PowerShellAnalyzer().analyze(workspace, "Get-ChildItem 2>/dev/null")
    with pytest.raises(ShellAnalysisError, match="相对路径"):
        await PowerShellAnalyzer().analyze(workspace, "Set-Location /workspace")


@pytest.mark.asyncio
async def test_powershell_analyzer_identifies_external_sensitive_and_policy_paths(
    tmp_path: Path,
):
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / ".env").write_text("SECRET=value", encoding="utf-8")
    workspace = Workspace.open(str(root))

    plan = await PowerShellAnalyzer().analyze(
        workspace,
        "Get-Content ..\\outside\\.env; Set-Content .my-rag\\permissions.json '{}'",
    )

    external = next(path for path in plan.paths if path.raw.endswith(".env"))
    policy = next(path for path in plan.paths if path.policy_file)
    assert external.external is True
    assert external.sensitive is True
    assert policy.write is True
    assert policy.external is False


@pytest.mark.asyncio
async def test_powershell_analyzer_tracks_external_location_and_provider_access(
    tmp_path: Path,
):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "outside.txt").write_text("outside", encoding="utf-8")
    workspace = Workspace.open(str(root))

    plan = await PowerShellAnalyzer().analyze(
        workspace,
        "Set-Location ..\\outside; Get-Content outside.txt; Get-Item HKLM:\\Software",
    )

    assert plan.commands[1].cwd == outside.as_posix()
    assert any(path.external and path.raw == "outside.txt" for path in plan.paths)
    provider = next(path for path in plan.paths if path.raw.startswith("HKLM:"))
    assert provider.external is True
    assert provider.sensitive is True


@pytest.mark.asyncio
async def test_powershell_executor_returns_tails_and_persists_full_streams(tmp_path: Path):
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(
        workspace,
        "Write-Output ('汉' * 6000); Write-Error ('错' * 6000); exit 7",
    )
    progress: list[tuple[str, str]] = []

    async def report(channel: str, text: str) -> None:
        progress.append((channel, text))

    run_id = "shell-output-test"
    try:
        async with ShellOutputCapture(
            run_id,
            "call-1",
            progress_sink=report,
            interval_seconds=0,
        ) as capture:
            result = await PowerShellExecutor().run(
                workspace,
                plan,
                timeout_seconds=30,
                output_sink=capture.write,
                max_output_bytes=4_096,
            )
            artifact_path = capture.log.path

        assert result.exit_code == 7
        assert result.truncated is True
        assert (
            len(result.stdout_tail.encode("utf-8")) + len(result.stderr_tail.encode("utf-8"))
            <= 4_104
        )
        artifact = artifact_path.read_bytes()
        assert len(artifact) > 20_000
        assert b"--- stdout ---" in artifact
        assert b"--- stderr ---" in artifact
        assert {channel for channel, _text in progress} == {"stdout", "stderr"}
    finally:
        delete_run_artifacts([run_id])


@pytest.mark.asyncio
async def test_powershell7_normalizes_native_and_managed_output_to_utf8(tmp_path: Path):
    workspace = Workspace.open(str(tmp_path))
    source = "import locale,sys;sys.stdout.buffer.write('原生中文\\n'.encode(locale.getencoding()))"
    command = f"& '{sys.executable}' -c \"{source}\"; Write-Output 'PowerShell中文'"
    plan = await PowerShellAnalyzer().analyze(workspace, command)

    result = await PowerShellExecutor().run(
        workspace,
        plan,
        timeout_seconds=30,
    )

    assert Path(plan.shell_path).name.casefold() == "pwsh.exe"
    assert int(plan.shell_version.split(".", 1)[0]) >= 7
    assert result.stdout_tail == "原生中文\nPowerShell中文\r\n"


@pytest.mark.asyncio
async def test_powershell_executor_limits_model_tail_to_two_thousand_lines(
    tmp_path: Path,
):
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(
        workspace,
        '1..2500 | ForEach-Object { Write-Output "line $_" }',
    )

    result = await PowerShellExecutor().run(
        workspace,
        plan,
        timeout_seconds=30,
    )

    assert result.exit_code == 0
    assert len(result.stdout_tail.splitlines()) == 2_000
    assert result.stdout_tail.startswith("line 501")
    assert result.truncated is True


@pytest.mark.asyncio
async def test_shell_tool_executes_verified_plan_and_returns_nonzero_result(tmp_path: Path):
    workspace = Workspace.open(str(tmp_path))
    policy = default_shell_policy()
    runtime = ToolRuntime(
        ToolRegistry([shell_tool(workspace)]),
        policy=ShellPermissionPolicy(
            workspace,
            policy,
            policy_hash(policy),
        ),
    )
    prepared = runtime.prepare(
        "shell",
        {"command": "Write-Output '工具输出'; Write-Error '错误输出'; exit 3"},
    )
    decision = (
        await runtime.preflight(
            ToolContext("shell-tool-test"),
            [("call", prepared)],
        )
    )["call"]

    try:
        invoked = await runtime.invoke(
            ToolContext("shell-tool-test"),
            prepared,
            artifact_call_id="call",
            preflight_context=decision.execution_context,
        )

        assert invoked.result.data["exit_code"] == 3
        assert invoked.result.data["result_scope"] == "process_exit_only"
        assert "工具输出" in invoked.result.data["stdout_tail"]
        assert "错误输出" in invoked.result.data["stderr_tail"]
        assert invoked.result.context_key.startswith("workspace:shell:")
        assert invoked.result.is_error is True
        assert (get_settings().context_artifact_dir / invoked.result.artifact_path).is_file()
    finally:
        delete_run_artifacts(["shell-tool-test"])


def test_shell_tool_rejects_unquoted_virtual_paths(tmp_path: Path):
    spec = shell_tool(Workspace.open(str(tmp_path)))

    with pytest.raises(ToolFailure, match="Shell 不解析"):
        spec.validate({"command": "Get-ChildItem @skill/"})
    with pytest.raises(ToolFailure, match="工作目录必须使用实际工作区相对路径"):
        spec.validate({"command": "Get-ChildItem", "cwd": "@workspace/src"})

    assert spec.validate({"command": 'rg "@skill/" backend'}).command == (
        'rg "@skill/" backend'
    )
