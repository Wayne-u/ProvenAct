import shutil
from pathlib import Path

import pytest

from app.runtime.execution.command_executor import CommandExecutor, CommandRequest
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
