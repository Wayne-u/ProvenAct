import shutil
import os
import sys
from pathlib import Path

import pytest

from app.runtime.execution.command_executor import CommandExecutor, CommandRequest
from app.runtime.execution.command_executor import CommandResult
from app.runtime.workspace.git_reader import GitReader
from app.runtime.workspace.paths import Workspace


async def git(root: Path, *arguments: str) -> None:
    result = await CommandExecutor().run(
        CommandRequest(("git", *arguments), root, timeout_seconds=20)
    )
    assert result.exit_code == 0, result.stderr


@pytest.mark.asyncio
async def test_git_reader_returns_relative_non_sensitive_status_and_diff(tmp_path: Path):
    if not shutil.which("git"):
        pytest.skip("git 不可用")
    await git(tmp_path, "init")
    await git(tmp_path, "config", "user.email", "test@example.com")
    await git(tmp_path, "config", "user.name", "Test")
    source = tmp_path / "main.py"
    source.write_text("value = 1\n", encoding="utf-8")
    await git(tmp_path, "add", "main.py")
    await git(tmp_path, "commit", "-m", "initial")
    source.write_text("value = 2\n", encoding="utf-8")
    (tmp_path / ".env").write_text("TOKEN=secret\n", encoding="utf-8")

    reader = GitReader(Workspace.open(str(tmp_path)))
    status = await reader.status()
    diff = await reader.diff("working", 10)

    assert status["changed_files"] == ["main.py"]
    assert diff.files == ["main.py"]
    assert "+value = 2" in diff.text
    assert diff.citations[0]["path"] == "main.py"
    assert str(tmp_path) not in str(diff.citations)


@pytest.mark.asyncio
async def test_git_reader_reports_non_git_workspace_concisely(tmp_path: Path):
    if not shutil.which("git"):
        pytest.skip("git 不可用")
    with pytest.raises(ValueError, match="不是 git 仓库") as exc_info:
        await GitReader(Workspace.open(str(tmp_path))).diff("all", 10)
    assert "usage:" not in str(exc_info.value)
    assert len(str(exc_info.value)) < 100


@pytest.mark.asyncio
async def test_git_reader_includes_safe_untracked_text_in_working_diff(tmp_path: Path):
    if not shutil.which("git"):
        pytest.skip("git 不可用")
    await git(tmp_path, "init")
    source = tmp_path / "new_module.py"
    source.write_text("value = 42\n", encoding="utf-8")
    cache = tmp_path / "__pycache__"
    cache.mkdir()
    (cache / "ignored.pyc").write_bytes(b"binary")

    diff = await GitReader(Workspace.open(str(tmp_path))).diff("working", 10)

    assert diff.files == ["new_module.py"]
    assert "--- a/new_module.py" in diff.text
    assert "+value = 42" in diff.text
    assert diff.citations[0]["locator"] == "untracked file"


@pytest.mark.asyncio
async def test_git_reader_skips_unreadable_untracked_files_without_hiding_safe_files(
    tmp_path: Path,
):
    if not shutil.which("git"):
        pytest.skip("git 不可用")
    await git(tmp_path, "init")
    (tmp_path / "a.bin").write_bytes(b"\x00binary")
    (tmp_path / "b.py").write_text("value = 7\n", encoding="utf-8")

    diff = await GitReader(Workspace.open(str(tmp_path))).diff("working", 1)

    assert diff.files == ["b.py"]
    assert "+value = 7" in diff.text
    assert diff.truncated is True


@pytest.mark.asyncio
async def test_git_reader_pins_executable_and_disables_repository_execution(tmp_path: Path):
    requests: list[CommandRequest] = []

    class RecordingExecutor:
        async def run(self, request: CommandRequest) -> CommandResult:
            requests.append(request)
            return CommandResult(request.argv, 0, "", "", 1, False, False)

    reader = GitReader(
        Workspace.open(str(tmp_path)),
        executor=RecordingExecutor(),
        git_executable=Path(sys.executable),
    )
    await reader.status()

    argv = requests[0].argv
    assert argv[0] == str(Path(sys.executable))
    assert "core.fsmonitor=false" in argv
    assert any(value.startswith("core.hooksPath=") for value in argv)


@pytest.mark.asyncio
async def test_git_reader_skips_a_user_writable_path_shadow_for_trusted_git(
    tmp_path: Path, monkeypatch
):
    workspace = tmp_path / "workspace"
    user_bin = tmp_path / "user-bin"
    trusted_bin = tmp_path / "trusted-bin"
    workspace.mkdir()
    user_bin.mkdir()
    trusted_bin.mkdir()
    filename = "git.exe" if os.name == "nt" else "git"
    executable = user_bin / filename
    trusted_executable = trusted_bin / filename
    executable.write_text("malicious", encoding="utf-8")
    trusted_executable.write_text("trusted fixture", encoding="utf-8")
    if os.name != "nt":
        executable.chmod(0o755)
        trusted_executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{user_bin}{os.pathsep}{trusted_bin}")
    monkeypatch.setattr(
        "app.runtime.execution.trusted_programs._trusted_roots",
        lambda: (trusted_bin.resolve(),),
    )
    requests: list[CommandRequest] = []

    class RecordingExecutor:
        async def run(self, request: CommandRequest) -> CommandResult:
            requests.append(request)
            return CommandResult(request.argv, 0, "", "", 1, False, False)

    status = await GitReader(
        Workspace.open(str(workspace)),
        executor=RecordingExecutor(),
    ).status()

    assert status["available"] is True
    assert requests[0].argv[0] == str(trusted_executable.resolve())
