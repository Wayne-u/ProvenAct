from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path

from .bfcl import run_bfcl, setup_runtime
from .harness_bench import run_harness_bench
from .octobench import _select_cases, run_octobench
from .report import build_report
from .runtime import (
    BENCHMARK_ROOT,
    IsolatedServer,
    RunStore,
    acceptance_api,
    profile_or_raise,
    write_json,
)
from .sources import setup_sources, source_lock, verify_sources


def _configure_d_drive_runtime() -> None:
    cache = BENCHMARK_ROOT / ".cache"
    temporary = cache / "tmp"
    for directory in (cache / "pip", temporary, cache / "huggingface"):
        directory.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        {
            "PIP_CACHE_DIR": str(cache / "pip"),
            "TEMP": str(temporary),
            "TMP": str(temporary),
            "HF_HOME": str(cache / "huggingface"),
            "XDG_CACHE_HOME": str(cache),
        }
    )


def _config(suite: str) -> dict:
    all_config = json.loads(
        (BENCHMARK_ROOT / "config.json").read_text(encoding="utf-8")
    )
    if suite not in all_config:
        raise RuntimeError(f"未知 suite: {suite}")
    return all_config[suite]


def _source_commits() -> dict[str, str]:
    return {
        name: spec["commit"]
        for name, spec in source_lock().items()
        if name != "crane"
    }


def _plan(suite: str) -> dict:
    sources = verify_sources()
    config = _config(suite)
    harness_source = Path(sources["harness_bench"])
    sys.path.insert(0, str(harness_source / "src"))
    from harnessbench.tasks import load_tasks

    tasks = load_tasks(harness_source / "tasks")
    harness_selection = config["harness_bench"]["task_ids"]
    harness_count = (
        len(tasks)
        if harness_selection == "all"
        else len(harness_selection)
    )
    octo_count = len(
        _select_cases(Path(sources["octobench_data"]), config["octobench"])
    )
    bfcl = config["bfcl"]
    return {
        "suite": suite,
        "case_counts": {
            "harness_bench": harness_count,
            "octobench": octo_count,
            "bfcl_v4": len(bfcl["categories"]) * bfcl["cases_per_category"],
        },
        "bfcl_categories": bfcl["categories"],
        "source_commits": _source_commits(),
    }


def _profiles() -> None:
    backend = str(BENCHMARK_ROOT.parent / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    from sqlalchemy import select

    from app.persistence.database import SessionLocal
    from app.persistence.models import ModelProfile

    with SessionLocal() as session:
        profiles = list(
            session.scalars(
                select(ModelProfile).where(
                    ModelProfile.kind == "chat",
                    ModelProfile.is_enabled.is_(True),
                )
            )
        )
    for profile in profiles:
        print(
            json.dumps(
                {
                    "id": profile.id,
                    "name": profile.name,
                    "provider": profile.provider,
                    "model": profile.model,
                    "has_api_key": bool(profile.api_key_ref),
                },
                ensure_ascii=False,
            )
        )


def _run(args) -> None:
    if not args.profile_id or not args.judge_profile_id:
        raise RuntimeError("正式运行必须显式提供 ProfileId 和 JudgeProfileId")
    sources = verify_sources()
    config = _config(args.suite)
    store = RunStore.create(args.suite, args.run_id)
    plan = _plan(args.suite)
    print(f"RUN_ID={store.root.name}", flush=True)
    with ExitStack() as stack:
        server = stack.enter_context(IsolatedServer(store.root))
        api = acceptance_api(server.api_root)
        stack.callback(api.close)
        target = profile_or_raise(api, args.profile_id)
        judge = profile_or_raise(api, args.judge_profile_id)
        manifest = {
            **plan,
            "profiles": {"target": target, "judge": judge},
        }
        write_json(store.root / "manifest.json", manifest)
        run_harness_bench(
            api,
            sources,
            store,
            args.profile_id,
            config["harness_bench"],
        )
        run_octobench(
            api,
            sources,
            store,
            args.profile_id,
            args.judge_profile_id,
            config["octobench"],
        )
        run_bfcl(sources, store, args.profile_id, config["bfcl"])
    report = build_report(store, manifest)
    print(json.dumps(report["scores"], ensure_ascii=False, indent=2))
    print(f"REPORT={store.root / 'summary.md'}")


def main() -> None:
    parser = argparse.ArgumentParser(description="LocalRAG harness evaluation")
    parser.add_argument(
        "action", choices=["setup", "profiles", "plan", "run"], nargs="?", default="plan"
    )
    parser.add_argument("--suite", choices=["smoke", "formal"], default="formal")
    parser.add_argument("--profile-id")
    parser.add_argument("--judge-profile-id")
    parser.add_argument("--run-id")
    args = parser.parse_args()
    _configure_d_drive_runtime()
    if args.action == "setup":
        print(json.dumps(setup_sources(), ensure_ascii=False, indent=2))
        print(f"BFCL_PYTHON={setup_runtime()}")
    elif args.action == "profiles":
        _profiles()
    elif args.action == "plan":
        print(json.dumps(_plan(args.suite), ensure_ascii=False, indent=2))
    else:
        _run(args)


if __name__ == "__main__":
    main()
