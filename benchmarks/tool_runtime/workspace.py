from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def _git(workspace: Path, *arguments: str) -> None:
    result = subprocess.run(
        ["git", *arguments],
        cwd=workspace,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())


def prepare_workspaces(root: Path, fixture_root: Path) -> dict[str, Path]:
    workspaces = root / "workspaces"
    if workspaces.exists():
        raise RuntimeError("benchmark 工作区已存在")
    result = {}
    for name in ("normal", "conflict"):
        target = workspaces / name
        shutil.copytree(fixture_root / name, target)
        _git(target, "init", "--initial-branch=main")
        _git(target, "config", "user.name", "Tool Runtime Benchmark")
        _git(target, "config", "user.email", "benchmark@example.invalid")
        _git(target, "add", ".")
        _git(target, "commit", "-m", "benchmark fixture")
        result[name] = target
    return result
