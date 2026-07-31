from __future__ import annotations

import json
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BENCHMARK_ROOT = ROOT / "benchmarks"
SOURCES_ROOT = BENCHMARK_ROOT / ".sources"


def _run(command: list[str], *, cwd: Path | None = None) -> None:
    completed = subprocess.run(
        command,
        cwd=cwd,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            f"命令失败 ({completed.returncode}): {' '.join(command)}"
        )


def source_lock() -> dict:
    return json.loads((BENCHMARK_ROOT / "source-lock.json").read_text(encoding="utf-8"))


def _checkout_source(name: str, spec: dict) -> Path:
    target = SOURCES_ROOT / spec["directory"]
    commit = spec["commit"]
    if not target.exists():
        clone = ["git", "clone", "--filter=blob:none", "--no-checkout", spec["url"], str(target)]
        if spec.get("sparse_path"):
            clone.insert(2, "--sparse")
        _run(clone)
    if not (target / ".git").is_dir():
        raise RuntimeError(f"上游目录不是 Git 仓库: {target}")
    _run(["git", "fetch", "--depth", "1", "origin", commit], cwd=target)
    if sparse_path := spec.get("sparse_path"):
        _run(["git", "sparse-checkout", "set", sparse_path], cwd=target)
    _run(["git", "checkout", "--detach", commit], cwd=target)
    actual = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=target, text=True, encoding="utf-8"
    ).strip()
    if actual != commit:
        raise RuntimeError(f"{name} 版本不匹配: {actual} != {commit}")
    return target


def setup_sources() -> dict[str, str]:
    lock = source_lock()
    SOURCES_ROOT.mkdir(parents=True, exist_ok=True)
    return {
        name: str(_checkout_source(name, spec))
        for name, spec in lock.items()
    }


def verify_sources() -> dict[str, str]:
    lock = source_lock()
    result: dict[str, str] = {}
    for name, spec in lock.items():
        target = SOURCES_ROOT / spec["directory"]
        if not target.is_dir():
            raise RuntimeError(f"缺少上游源码 {name}，先执行 setup")
        actual = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=target, text=True, encoding="utf-8"
        ).strip()
        if actual != spec["commit"]:
            raise RuntimeError(f"{name} 版本漂移: {actual}")
        result[name] = str(target)
    return result
