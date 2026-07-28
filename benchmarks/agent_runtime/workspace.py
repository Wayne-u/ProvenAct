from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path


def prepare_workspace(root: Path, fixtures: Path) -> Path:
    workspace = root / "workspace"
    if workspace.exists():
        raise RuntimeError(f"benchmark 工作区已存在：{workspace}")
    shutil.copytree(fixtures, workspace)
    for command in (
        ["git", "init", "-q"],
        ["git", "config", "user.email", "benchmark@example.invalid"],
        ["git", "config", "user.name", "Agent Runtime Benchmark"],
        ["git", "add", "."],
        ["git", "commit", "-qm", "benchmark fixture"],
    ):
        subprocess.run(command, cwd=workspace, check=True, capture_output=True, text=True)
    return workspace


def workspace_hashes(workspace: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(workspace.rglob("*")):
        if not path.is_file() or ".git" in path.parts:
            continue
        relative = path.relative_to(workspace).as_posix()
        hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes
