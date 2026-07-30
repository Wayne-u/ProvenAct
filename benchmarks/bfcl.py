from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from .runtime import ROOT, RunStore


RUNTIME_ROOT = ROOT / "benchmarks" / ".bfcl-runtime"


def runtime_python() -> Path:
    return RUNTIME_ROOT / "Scripts" / "python.exe"


def setup_runtime() -> Path:
    python = runtime_python()
    if not python.is_file():
        subprocess.run(
            [sys.executable, "-m", "venv", str(RUNTIME_ROOT)],
            check=True,
        )
    marker = RUNTIME_ROOT / ".requirements-ready"
    requirements = ROOT / "benchmarks" / "bfcl-requirements.txt"
    fingerprint = requirements.read_text(encoding="utf-8")
    if not marker.is_file() or marker.read_text(encoding="utf-8") != fingerprint:
        subprocess.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "-r",
                str(requirements),
            ],
            check=True,
        )
        marker.write_text(fingerprint, encoding="utf-8")
    return python


def _connection(profile_id: str) -> dict[str, str]:
    backend = str(ROOT / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    from sqlalchemy import select

    from app.features.models.credentials import read_api_key
    from app.features.models.providers import provider_adapter
    from app.persistence.database import SessionLocal
    from app.persistence.models import ModelProfile

    with SessionLocal() as session:
        profile = session.scalar(
            select(ModelProfile).where(ModelProfile.id == profile_id)
        )
        if profile is None:
            raise RuntimeError(f"BFCL 模型配置不存在: {profile_id}")
        provider = provider_adapter(profile.provider, profile.base_url)
        return {
            "model": profile.model,
            "base_url": provider.normalize_base_url(profile.base_url) + "/",
            "api_key": read_api_key(profile.api_key_ref),
        }


def run_bfcl(
    sources: dict[str, str],
    store: RunStore,
    profile_id: str,
    config: dict,
    thinking_options: dict,
) -> list[dict]:
    if not runtime_python().is_file():
        raise RuntimeError("缺少 BFCL 独立环境，先执行 setup")
    output = store.root / "bfcl_v4"
    summary_path = output / "summary.json"
    if not summary_path.is_file():
        connection = _connection(profile_id)
        environment = os.environ.copy()
        environment["OPENAI_API_KEY"] = connection["api_key"]
        environment["OPENAI_BASE_URL"] = connection["base_url"]
        environment["BFCL_THINKING_OPTIONS"] = json.dumps(thinking_options)
        source = (
            Path(sources["bfcl"]) / "berkeley-function-call-leaderboard"
        )
        selection_path = output / "requested-selection.json"
        selection_path.parent.mkdir(parents=True, exist_ok=True)
        selection_path.write_text(
            json.dumps(
                config["selected_ids_by_category"],
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        command = [
            str(runtime_python()),
            str(ROOT / "benchmarks" / "bfcl_worker.py"),
            "--source",
            str(source),
            "--output",
            str(output),
            "--model",
            connection["model"],
            "--selection",
            str(selection_path),
        ]
        completed = subprocess.run(command, env=environment, check=False)
        if completed.returncode:
            raise RuntimeError(f"BFCL worker 失败: {completed.returncode}")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    for case in summary["cases"]:
        store.save_case("bfcl_v4", case["case_id"], case)
    return summary["cases"]
