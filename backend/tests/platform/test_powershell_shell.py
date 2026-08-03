"""PowerShell analysis, execution and policy integration."""

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.config import get_settings
from app.features.projects.shell_policy import default_shell_policy, policy_hash
from app.features.tools.shell import ShellInput, run_shell, shell_tool
from app.features.tools.shell_permission import ShellPermissionPolicy
from app.runtime.execution.powershell_analyzer import (
    PowerShellAnalyzer,
    ShellAnalysisError,
    verify_shell_plan,
)
from app.runtime.execution.powershell_effects import is_strictly_read_only
from app.runtime.execution.powershell_parser import PARSER_SCRIPT
from app.runtime.execution.command_executor import CommandResult
from app.runtime.execution.shell_executor import (
    PowerShellExecutor,
    ShellExecutionResult,
)
from app.runtime.execution.shell_output import ShellOutputCapture
from app.runtime.tools.artifacts import delete_run_artifacts
from app.runtime.tools.contracts import ToolContext, ToolRegistry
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

    plans = [await PowerShellAnalyzer().analyze(workspace, command) for command in commands]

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
async def test_shell_effect_classifier_requires_every_command_to_be_strictly_read_only(
    tmp_path: Path,
):
    workspace = Workspace.open(str(tmp_path))
    (tmp_path / "input.txt").write_text("value", encoding="utf-8")
    analyzer = PowerShellAnalyzer()

    readonly = await analyzer.analyze(
        workspace,
        "Get-Content input.txt | Select-Object -First 1; rg -n value .",
    )
    write = await analyzer.analyze(workspace, "Set-Content output.txt value")
    script = await analyzer.analyze(workspace, "python script.py")
    redirected = await analyzer.analyze(workspace, "Get-Content input.txt 2>&1")
    environment = await analyzer.analyze(
        workspace,
        "$env:EXAMPLE = 'changed'; Get-Content input.txt",
    )
    static_method = await analyzer.analyze(
        workspace,
        "[IO.File]::WriteAllText('output.txt', 'changed'); Get-Content input.txt",
    )

    assert is_strictly_read_only(readonly) is True
    assert is_strictly_read_only(write) is False
    assert is_strictly_read_only(script) is False
    assert is_strictly_read_only(redirected) is False
    assert is_strictly_read_only(environment) is False
    assert is_strictly_read_only(static_method) is False


@pytest.mark.asyncio
async def test_shell_tool_resolves_read_and_write_execution_profiles(tmp_path: Path):
    workspace = Workspace.open(str(tmp_path))
    analyzer = PowerShellAnalyzer()
    spec = shell_tool(workspace)
    readonly = spec.validate({"command": "Get-ChildItem"})
    write = spec.validate({"command": "Set-Content output.txt changed"})
    background = spec.validate({"command": "Get-ChildItem", "background": True})
    readonly_plan = await analyzer.analyze(workspace, readonly.command)
    write_plan = await analyzer.analyze(workspace, write.command)

    read_profile = spec.resolve_execution(
        readonly,
        {"shell_plan": readonly_plan.model_dump(mode="json")},
    )
    write_profile = spec.resolve_execution(
        write,
        {"shell_plan": write_plan.model_dump(mode="json")},
    )
    deferred_profile = spec.resolve_execution(
        background,
        {"shell_plan": readonly_plan.model_dump(mode="json")},
    )

    assert (read_profile.effect, read_profile.access) == (
        "read_only",
        "workspace_read",
    )
    assert (write_profile.effect, write_profile.access) == (
        "mutating",
        "workspace_write",
    )
    assert (deferred_profile.effect, deferred_profile.access) == (
        "read_only",
        "workspace_read",
    )
    assert read_profile.access_lock == "handler"
    assert write_profile.mutation_audit == "handler"


@pytest.mark.asyncio
async def test_shell_contract_has_no_default_lifetime_and_invalid_policy_denies_execution(
    tmp_path: Path,
):
    workspace = Workspace.open(str(tmp_path))
    policy = default_shell_policy()
    runtime = ToolRuntime(
        ToolRegistry([shell_tool(workspace)]),
        policy=ShellPermissionPolicy(
            workspace,
            policy,
            policy_hash(policy),
            shell_available=False,
        ),
    )
    prepared = runtime.prepare("shell", {"command": "Get-ChildItem"})

    decisions = await runtime.preflight(ToolContext("run"), [("shell", prepared)])

    assert prepared.parameters.timeout_seconds is None
    assert "不要把只是执行较久的普通命令设为后台" in (runtime.registry.get("shell").description)
    assert decisions["shell"].action == "deny"
    assert decisions["shell"].failure_code == "CAPABILITY_UNAVAILABLE"


@pytest.mark.asyncio
async def test_shell_process_gate_limits_all_workspaces(monkeypatch, tmp_path: Path):
    import app.runtime.execution.shell_executor as shell_executor

    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(workspace, "Get-ChildItem")
    active = 0
    peak = 0
    two_started = asyncio.Event()
    release = asyncio.Event()

    async def controlled_run(_executor, request):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 2:
            two_started.set()
        try:
            await release.wait()
        finally:
            active -= 1
        return CommandResult(request.argv, 0, "", "", 1, False, False)

    shell_executor._PROCESS_GATES.clear()
    monkeypatch.setattr(
        shell_executor,
        "get_settings",
        lambda: SimpleNamespace(shell_process_parallelism=2),
    )
    monkeypatch.setattr(shell_executor.CommandExecutor, "run", controlled_run)

    tasks = [
        asyncio.create_task(PowerShellExecutor().run(workspace, plan, timeout_seconds=30))
        for _ in range(3)
    ]
    await asyncio.wait_for(two_started.wait(), timeout=2)
    await asyncio.sleep(0)
    assert peak == 2
    release.set()
    await asyncio.gather(*tasks)


@pytest.mark.asyncio
async def test_shell_runtime_parallelizes_reads_and_serializes_writes(
    monkeypatch,
    tmp_path: Path,
):
    workspace = Workspace.open(str(tmp_path))
    analyzer = PowerShellAnalyzer()
    spec = shell_tool(workspace)
    runtime = ToolRuntime(ToolRegistry([spec]))
    active = 0
    peak = 0

    async def controlled_run(_executor, _workspace, plan, **_kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.05)
        active -= 1
        return ShellExecutionResult(
            plan.command, str(_workspace.root), 0, "", "", 50, False, False
        )

    monkeypatch.setattr(PowerShellExecutor, "run", controlled_run)

    async def invoke_pair(command: str, prefix: str) -> int:
        nonlocal peak
        peak = 0
        plan = await analyzer.analyze(workspace, command)
        prepared = runtime.prepare("shell", {"command": command})
        await asyncio.gather(
            *[
                runtime.invoke(
                    ToolContext(prefix),
                    prepared,
                    artifact_call_id=f"{prefix}-{index}",
                    preflight_context={"shell_plan": plan.model_dump(mode="json")},
                )
                for index in range(2)
            ]
        )
        return peak

    try:
        assert await invoke_pair("Get-ChildItem", "shell-read") == 2
        assert await invoke_pair("Set-Content output.txt changed", "shell-write") == 1

        roots = [tmp_path / "workspace-a", tmp_path / "workspace-b"]
        for root in roots:
            root.mkdir()
        other_workspaces = [Workspace.open(str(root)) for root in roots]
        other_runtimes = [
            ToolRuntime(ToolRegistry([shell_tool(current)])) for current in other_workspaces
        ]
        command = "Set-Content output.txt changed"
        plans = [await analyzer.analyze(current, command) for current in other_workspaces]
        prepared = [current.prepare("shell", {"command": command}) for current in other_runtimes]
        peak = 0
        await asyncio.gather(
            *[
                current.invoke(
                    ToolContext("shell-separate-workspaces"),
                    call,
                    artifact_call_id=f"separate-{index}",
                    preflight_context={"shell_plan": plan.model_dump(mode="json")},
                )
                for index, (current, call, plan) in enumerate(
                    zip(other_runtimes, prepared, plans, strict=True)
                )
            ]
        )
        assert peak == 2
    finally:
        delete_run_artifacts(["shell-read", "shell-write", "shell-separate-workspaces"])


@pytest.mark.asyncio
async def test_foreground_shell_reports_detected_powershell_version(
    monkeypatch,
    tmp_path: Path,
):
    workspace = Workspace.open(str(tmp_path))
    plan = await PowerShellAnalyzer().analyze(workspace, "Get-ChildItem")

    async def completed(*_args, **_kwargs):
        return ShellExecutionResult(
            plan.command, str(workspace.root), 0, "", "", 1, False, False
        )

    monkeypatch.setattr(PowerShellExecutor, "run", completed)
    try:
        result = await run_shell(
            workspace,
            ToolContext(
                "shell-version",
                call_id="version",
                preflight={"shell_plan": plan.model_dump(mode="json")},
            ),
            ShellInput(command="Get-ChildItem"),
        )

        assert result.fields[0].label == "Shell"
        assert result.fields[0].value == f"PowerShell {plan.shell_version}"
        assert result.data["cwd"] == str(tmp_path.resolve())
        assert result.fields[2].value == str(tmp_path.resolve())
    finally:
        delete_run_artifacts(["shell-version"])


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
        "Get-Content ..\\outside\\.env; Set-Content .provenact\\permissions.json '{}'",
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
async def test_powershell_executor_limits_model_excerpt_to_two_thousand_lines(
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
    assert result.stdout_tail.startswith("line 1")
    assert "... 501 lines omitted ..." in result.stdout_tail
    assert result.stdout_tail.rstrip().endswith("line 2500")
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
        assert invoked.result.is_error is False
        assert invoked.result.data["completion_status"] == "command_nonzero"
        assert invoked.result.data["command_succeeded"] is False
        assert (get_settings().context_artifact_dir / invoked.result.artifact_path).is_file()
    finally:
        delete_run_artifacts(["shell-tool-test"])


@pytest.mark.asyncio
async def test_shell_tool_uses_real_absolute_workspace_path(tmp_path: Path):
    source = tmp_path / "input.txt"
    source.write_text("通用 Skill 链路", encoding="utf-8")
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
    escaped = str(source.resolve()).replace("'", "''")
    command = f"Get-Content -Raw -Encoding utf8 '{escaped}'"
    prepared = runtime.prepare("shell", {"command": command})
    decision = (await runtime.preflight(ToolContext("virtual-workspace"), [("call", prepared)]))[
        "call"
    ]

    try:
        assert decision.action == "allow"
        plan = decision.execution_context["shell_plan"]
        assert plan["command"] == command
        invoked = await runtime.invoke(
            ToolContext("virtual-workspace"),
            prepared,
            artifact_call_id="call",
            preflight_context=decision.execution_context,
        )
        assert invoked.result.data["exit_code"] == 0
        assert invoked.result.data["stdout_tail"].strip() == "通用 Skill 链路"
        assert invoked.result.fields[1].value == command
    finally:
        delete_run_artifacts(["virtual-workspace"])


@pytest.mark.asyncio
async def test_powershell_executor_injects_authoritative_workspace_root(tmp_path: Path):
    workspace = Workspace.open(str(tmp_path))

    result = await PowerShellExecutor().run_user_command(
        workspace, "Write-Output $env:PROVENACT_WORKSPACE_ROOT"
    )

    assert Path(result.stdout_tail.strip()) == tmp_path.resolve()


@pytest.mark.asyncio
async def test_shell_tool_does_not_reinterpret_at_prefixed_text(tmp_path: Path):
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
    command = "Write-Output '@skill/example'"
    prepared = runtime.prepare("shell", {"command": command})
    decision = (await runtime.preflight(ToolContext("literal-at"), [("call", prepared)]))["call"]

    assert decision.action == "allow"
    assert decision.execution_context["shell_plan"]["command"] == command


def test_shell_tool_accepts_real_absolute_working_directory(tmp_path: Path):
    spec = shell_tool(Workspace.open(str(tmp_path)))
    validated = spec.validate({"command": "Get-ChildItem", "cwd": str(tmp_path.resolve())})
    assert validated.cwd == str(tmp_path.resolve())
