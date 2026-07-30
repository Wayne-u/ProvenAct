from __future__ import annotations

import json
import hashlib
import subprocess
import tarfile
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BENCHMARK_ROOT = ROOT / "benchmarks"
SOURCES_ROOT = BENCHMARK_ROOT / ".sources"
TOOLS_ROOT = BENCHMARK_ROOT / ".tools"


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


def _install_crane(spec: dict) -> Path:
    executable = TOOLS_ROOT / "crane.exe"
    if executable.is_file():
        actual = hashlib.sha256(executable.read_bytes()).hexdigest()
        if actual != spec["executable_sha256"]:
            raise RuntimeError("现有 crane.exe SHA-256 不匹配")
        return executable
    TOOLS_ROOT.mkdir(parents=True, exist_ok=True)
    archive = TOOLS_ROOT / "go-containerregistry.tar.gz"
    urllib.request.urlretrieve(spec["url"], archive)
    with tarfile.open(archive, "r:gz") as source:
        member = next(
            (item for item in source.getmembers() if Path(item.name).name == "crane.exe"),
            None,
        )
        if member is None:
            raise RuntimeError("crane 发布包中没有 crane.exe")
        member.name = "crane.exe"
        source.extract(member, TOOLS_ROOT)
    archive.unlink()
    actual = hashlib.sha256(executable.read_bytes()).hexdigest()
    if actual != spec["executable_sha256"]:
        executable.unlink()
        raise RuntimeError("下载的 crane.exe SHA-256 不匹配")
    return executable


def _lock_octobench_images(crane: Path) -> Path:
    data = SOURCES_ROOT / "octobench-data"
    categories = {"Skill", "AGENTS.md", "SP", "User Query", "Conflict"}
    rows: list[dict] = []
    for name in ("OctoBench.jsonl", "conflicts.jsonl"):
        rows.extend(
            json.loads(line)
            for line in (data / name).read_text(encoding="utf-8").splitlines()
            if line
        )
    images = sorted(
        {row["image"] for row in rows if row["category"] in categories}
    )
    path = BENCHMARK_ROOT / "octobench-image-lock.json"
    existing = (
        json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    )
    resolved: dict[str, str] = {
        image: existing[image] for image in images if image in existing
    }
    for image in images:
        if image in resolved:
            continue
        digest = subprocess.check_output(
            [str(crane), "digest", image],
            text=True,
            encoding="utf-8",
        ).strip()
        repository = image.rsplit(":", 1)[0]
        resolved[image] = f"{repository}@{digest}"
    path.write_text(
        json.dumps(resolved, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def setup_sources(*, include_crane: bool = True) -> dict[str, str]:
    lock = source_lock()
    SOURCES_ROOT.mkdir(parents=True, exist_ok=True)
    resolved = {
        name: str(_checkout_source(name, spec))
        for name, spec in lock.items()
        if name != "crane"
    }
    if include_crane:
        crane = _install_crane(lock["crane"])
        resolved["crane"] = str(crane)
        resolved["octobench_image_lock"] = str(_lock_octobench_images(crane))
    return resolved


def verify_sources(*, require_crane: bool = True) -> dict[str, str]:
    lock = source_lock()
    result: dict[str, str] = {}
    for name, spec in lock.items():
        if name == "crane":
            continue
        target = SOURCES_ROOT / spec["directory"]
        if not target.is_dir():
            raise RuntimeError(f"缺少上游源码 {name}，先执行 setup")
        actual = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=target, text=True, encoding="utf-8"
        ).strip()
        if actual != spec["commit"]:
            raise RuntimeError(f"{name} 版本漂移: {actual}")
        result[name] = str(target)
    crane = TOOLS_ROOT / "crane.exe"
    if require_crane and not crane.is_file():
        raise RuntimeError("缺少 crane.exe，先执行 setup")
    if crane.is_file():
        result["crane"] = str(crane)
    image_lock = BENCHMARK_ROOT / "octobench-image-lock.json"
    if require_crane and not image_lock.is_file():
        raise RuntimeError("缺少 OctoBench OCI digest lock，先执行 setup")
    if image_lock.is_file():
        result["octobench_image_lock"] = str(image_lock)
    return result
