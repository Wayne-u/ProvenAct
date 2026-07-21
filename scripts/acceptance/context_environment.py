from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from pathlib import Path

import httpx


def run_process(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
    )


def create_git_baseline(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=False)
    (root / ".gitignore").write_text("build/\nacceptance-build/\n", encoding="utf-8")
    for command in (
        ["git", "init", "-q"],
        ["git", "add", "."],
        [
            "git",
            "-c",
            "user.name=Context Acceptance",
            "-c",
            "user.email=context@example.invalid",
            "commit",
            "-qm",
            "acceptance baseline",
        ],
    ):
        completed = run_process(command, root)
        if completed.returncode:
            raise RuntimeError(completed.stderr or completed.stdout)


def backup_database(source: Path, target: Path) -> None:
    if not source.is_file():
        raise RuntimeError("真实业务验收缺少现有 metadata.db")
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(source) as source_db, sqlite3.connect(target) as target_db:
        source_db.backup(target_db)


def wait_for_health(
    base_url: str, process: subprocess.Popen, timeout: float = 90
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"隔离后端提前退出：{process.returncode}")
        try:
            if httpx.get(f"{base_url}/health", timeout=2).is_success:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise TimeoutError("隔离后端启动超时")


def build_project(root: Path, output: Path, label: str) -> dict:
    build = root / "acceptance-build"
    commands = [
        ["cmake", "-S", ".", "-B", str(build)],
        ["cmake", "--build", str(build), "--config", "Release"],
        ["ctest", "--test-dir", str(build), "-C", "Release", "--output-on-failure"],
    ]
    results = []
    for command in commands:
        completed = run_process(command, root)
        results.append(
            {
                "command": command,
                "returncode": completed.returncode,
                "stdout": completed.stdout,
                "stderr": completed.stderr,
            }
        )
        if completed.returncode:
            break
    log = output / f"build-{label}.json"
    log.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    passed = len(results) == 3 and all(item["returncode"] == 0 for item in results)
    if passed and "No tests were found" in results[-1]["stdout"]:
        passed = False
    return {"passed": passed, "log": str(log), "commands": results}


def framework_components(root: Path) -> dict[str, bool]:
    text = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in root.rglob("*")
        if path.is_file()
        and ".git" not in path.parts
        and "acceptance-build" not in path.parts
        and path.suffix.casefold() in {".h", ".hpp", ".cc", ".cpp", ".md", ".txt"}
    ).casefold()
    return {
        "mlp": "mlp" in text or "multilayer" in text,
        "cnn_conv2d": "conv2d" in text or "convolution" in text,
        "transformer": "transformer" in text
        and ("attention" in text or "multihead" in text),
        "training_or_forward": "forward" in text
        and ("train" in text or "backward" in text),
        "cmake": (root / "CMakeLists.txt").is_file(),
        "tests": "add_test" in text or "ctest" in text,
    }
