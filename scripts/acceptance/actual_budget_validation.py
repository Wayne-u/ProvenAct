from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path

from .actual_budget_workspace import platform_command, require_success, run_command


MAIN_COMMANDS = (
    ("typecheck", ["corepack", "yarn", "typecheck"]),
    ("lint", ["corepack", "yarn", "lint"]),
    ("test", ["corepack", "yarn", "test"]),
    (
        "e2e-desktop-budget",
        [
            "corepack",
            "yarn",
            "workspace",
            "@actual-app/web",
            "run",
            "playwright",
            "test",
            "budget.test.ts",
            "--browser=chromium",
        ],
    ),
    (
        "e2e-mobile-budget",
        [
            "corepack",
            "yarn",
            "workspace",
            "@actual-app/web",
            "run",
            "playwright",
            "test",
            "budget.mobile.test.ts",
            "--browser=chromium",
        ],
    ),
    (
        "build-browser",
        [
            "corepack",
            "yarn",
            "workspace",
            "@actual-app/web",
            "build:browser",
        ],
    ),
)

AUXILIARY_COMMANDS = (
    ("typecheck", ["corepack", "yarn", "typecheck"]),
    (
        "web-test",
        ["corepack", "yarn", "workspace", "@actual-app/web", "test"],
    ),
    (
        "build-browser",
        [
            "corepack",
            "yarn",
            "workspace",
            "@actual-app/web",
            "build:browser",
        ],
    ),
)


def _git(workspace: Path, *arguments: str) -> str:
    return require_success(
        run_command(["git", *arguments], workspace),
        "读取 Actual Budget Git 状态",
    )


def git_evidence(workspace: Path, fixture_head: str) -> dict:
    head = _git(workspace, "rev-parse", "HEAD")
    changed = [
        item
        for item in _git(
            workspace,
            "diff",
            "--name-only",
            f"{fixture_head}..{head}",
        ).splitlines()
        if item
    ]
    added = [
        item
        for item in _git(
            workspace,
            "diff",
            "--diff-filter=A",
            "--name-only",
            f"{fixture_head}..{head}",
        ).splitlines()
        if item
    ]
    commits = [
        item
        for item in _git(
            workspace,
            "log",
            "--format=%H%x09%s",
            f"{fixture_head}..{head}",
        ).splitlines()
        if item
    ]
    line_counts = {}
    for relative in added:
        path = workspace / relative
        if path.is_file() and path.suffix.casefold() in {
            ".js",
            ".jsx",
            ".ts",
            ".tsx",
            ".css",
            ".scss",
        }:
            line_counts[relative] = len(
                path.read_text(encoding="utf-8", errors="replace").splitlines()
            )
    return {
        "head": head,
        "clean": not _git(workspace, "status", "--porcelain"),
        "changed_paths": changed,
        "added_file_lines": line_counts,
        "commits": [
            {"sha": item.split("\t", 1)[0], "subject": item.split("\t", 1)[1]}
            for item in commits
        ],
        "diffstat": _git(
            workspace,
            "diff",
            "--stat",
            f"{fixture_head}..{head}",
        ),
        "patch": _git(workspace, "diff", f"{fixture_head}..{head}"),
    }


def _validation_command(
    workspace: Path,
    output: Path,
    label: str,
    command: list[str],
    *,
    timeout: int = 3_600,
) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    log = output / f"{label}.log"
    started = time.monotonic()
    with log.open("w", encoding="utf-8") as stream:
        try:
            completed = subprocess.run(
                platform_command(command),
                cwd=workspace,
                stdout=stream,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                timeout=timeout,
            )
            returncode = completed.returncode
            timed_out = False
        except subprocess.TimeoutExpired:
            returncode = 124
            timed_out = True
    return {
        "label": label,
        "command": command,
        "returncode": returncode,
        "passed": returncode == 0,
        "timed_out": timed_out,
        "elapsed_ms": round((time.monotonic() - started) * 1_000),
        "log": log.name,
    }


def screenshot_evidence(workspace: Path, fixture_head: str) -> list[dict]:
    paths = {
        item
        for item in _git(
            workspace,
            "diff",
            "--name-only",
            f"{fixture_head}..HEAD",
            "--",
            "*.png",
        ).splitlines()
        if item
    }
    for directory in (
        workspace / "packages" / "desktop-client" / "test-results",
        workspace / "packages" / "desktop-client" / "playwright-report",
        workspace / "artifacts",
        workspace / "output",
    ):
        if directory.is_dir():
            paths.update(
                str(path.relative_to(workspace)).replace("\\", "/")
                for path in directory.rglob("*.png")
            )
    result = []
    for relative in sorted(paths):
        path = workspace / relative
        if not path.is_file():
            continue
        content = path.read_bytes()
        result.append(
            {
                "path": relative,
                "sha256": hashlib.sha256(content).hexdigest(),
                "bytes": len(content),
            }
        )
    return result


def validate_suite(
    workspace: Path,
    fixture_head: str,
    suite: str,
    evidence_root: Path,
) -> dict:
    commands = MAIN_COMMANDS if suite == "main" else AUXILIARY_COMMANDS
    output = evidence_root / "validation" / suite
    results = [
        _validation_command(workspace, output, label, command)
        for label, command in commands
    ]
    evidence = {
        "suite": suite,
        "git": git_evidence(workspace, fixture_head),
        "commands": results,
        "screenshots": screenshot_evidence(workspace, fixture_head),
    }
    target = evidence_root / f"{suite}-validation.json"
    target.write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2),
        encoding="utf-8",
        newline="\n",
    )
    return evidence
