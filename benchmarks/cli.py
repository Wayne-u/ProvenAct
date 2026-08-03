from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path

from .harness_bench import load_harness_tasks, run_harness_bench, run_skill_harness
from .oracle_compat import ORACLE_COMPAT_VERSION
from .report import build_report
from .runtime import (
    BENCHMARK_ROOT,
    IsolatedServer,
    RunStore,
    acceptance_api,
    profile_or_raise,
    write_json,
)
from .selection import (
    apply_overrides,
    filter_unsupported_vision_tasks,
    select_harness_tasks,
)
from .skill_harness.validation import validate_skill_harness
from .sources import setup_sources, source_lock, verify_sources
from .thinking import resolve_thinking


def _configure_d_drive_runtime() -> None:
    cache = BENCHMARK_ROOT / ".cache"
    temporary = cache / "tmp"
    for directory in (cache / "pip", temporary):
        directory.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        {
            "PIP_CACHE_DIR": str(cache / "pip"),
            "TEMP": str(temporary),
            "TMP": str(temporary),
            "XDG_CACHE_HOME": str(cache),
            "PYTHONUTF8": "1",
        }
    )


def _config(suite: str) -> dict:
    all_config = json.loads(
        (BENCHMARK_ROOT / "config.json").read_text(encoding="utf-8")
    )
    if suite not in all_config:
        raise RuntimeError(f"未知 suite: {suite}")
    return all_config[suite]


def _task_fingerprint(task) -> str:
    digest = hashlib.sha256()
    for path in sorted(task.task_dir.rglob("*")):
        if (
            not path.is_file()
            or "__pycache__" in path.parts
            or path.suffix in {".pyc", ".pyo"}
        ):
            continue
        digest.update(path.relative_to(task.task_dir).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _prepare(
    args,
    target_profile: dict | None = None,
) -> tuple[dict, dict, dict[str, str]]:
    sources = verify_sources()
    config = apply_overrides(_config(args.suite), args)
    enabled = set(config["enabled_benchmarks"])
    harness_source = Path(sources["harness_bench"])
    sys.path.insert(0, str(harness_source / "src"))
    from harnessbench.tasks import load_tasks

    harness_tasks = load_harness_tasks(harness_source)
    skill_tasks = load_tasks(BENCHMARK_ROOT / "skill_harness" / "tasks")
    selection = {
        "harness_bench": (
            select_harness_tasks(
                harness_tasks,
                config["harness_bench"],
                label="harness_bench",
            )
            if "harness_bench" in enabled
            else []
        ),
        "skill_harness": (
            select_harness_tasks(
                skill_tasks,
                config["skill_harness"],
                label="skill_harness",
            )
            if "skill_harness" in enabled
            else []
        ),
    }
    skipped = {"harness_bench": []}
    if target_profile is not None and "harness_bench" in enabled:
        selection["harness_bench"], skipped["harness_bench"] = (
            filter_unsupported_vision_tasks(
                selection["harness_bench"],
                harness_tasks,
                supports_vision=bool(target_profile.get("supports_vision")),
            )
        )
    selection_hash = hashlib.sha256(
        json.dumps(
            {
                "selection": selection,
                "task_fingerprints": {
                    "harness_bench": {
                        task_id: _task_fingerprint(harness_tasks[task_id])
                        for task_id in selection["harness_bench"]
                    },
                    "skill_harness": {
                        task_id: _task_fingerprint(skill_tasks[task_id])
                        for task_id in selection["skill_harness"]
                    },
                },
                "thinking_effort": config["thinking_effort"],
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    plan = {
        "suite": args.suite,
        "enabled_benchmarks": config["enabled_benchmarks"],
        "case_counts": {
            benchmark: len(task_ids)
            for benchmark, task_ids in selection.items()
        },
        "selection": selection,
        "skipped": skipped,
        "selection_hash": selection_hash,
        "thinking": {"target": {"requested": config["thinking_effort"]}},
        "source_commits": {
            name: spec["commit"] for name, spec in source_lock().items()
        },
        "oracle_compat_version": ORACLE_COMPAT_VERSION,
    }
    return plan, config, sources


def _database_profiles() -> list[dict]:
    backend = str(BENCHMARK_ROOT.parent / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    from sqlalchemy import select

    from app.persistence.database import SessionLocal
    from app.persistence.models import ModelProfile

    with SessionLocal() as session:
        rows = list(
            session.scalars(
                select(ModelProfile).where(
                    ModelProfile.kind == "chat",
                    ModelProfile.is_enabled.is_(True),
                )
            )
        )
        return [
            {
                "id": row.id,
                "name": row.name,
                "kind": row.kind,
                "provider": row.provider,
                "base_url": row.base_url,
                "model": row.model,
                "has_api_key": bool(row.api_key_ref),
                "supports_vision": bool(row.supports_vision),
            }
            for row in rows
        ]


def _profiles() -> None:
    for profile in _database_profiles():
        thinking = {}
        for effort in ("off", "low", "medium", "high", "xhigh", "max"):
            try:
                thinking[effort] = resolve_thinking(profile, effort)[
                    "effective_reasoning_effort"
                ]
            except RuntimeError:
                thinking[effort] = "unsupported"
        print(json.dumps({**profile, "thinking": thinking}, ensure_ascii=False))


def _run(args) -> None:
    if not args.profile_id:
        raise RuntimeError("运行必须显式提供 ProfileId")
    store = RunStore.create(args.suite, args.run_id)
    print(f"RUN_ID={store.root.name}", flush=True)
    with ExitStack() as stack:
        server = stack.enter_context(IsolatedServer(store.root))
        api = acceptance_api(server.api_root)
        stack.callback(api.close)
        target = profile_or_raise(api, args.profile_id)
        plan, config, sources = _prepare(args, target)
        plan["thinking"] = {
            "target": resolve_thinking(target, config["thinking_effort"])
        }
        manifest = {**plan, "profiles": {"target": target}}
        manifest_path = store.root / "manifest.json"
        if manifest_path.is_file():
            previous = json.loads(manifest_path.read_text(encoding="utf-8"))
            same_run = (
                previous.get("selection_hash") == manifest["selection_hash"]
                and previous["profiles"]["target"]["id"] == args.profile_id
                and previous["profiles"]["target"]["model"] == target["model"]
            )
            if not same_run:
                raise RuntimeError("RunId 已绑定其他选择或模型，不能混合续跑")
            write_json(manifest_path, manifest)
        else:
            write_json(manifest_path, manifest)
        enabled = set(config["enabled_benchmarks"])
        if "harness_bench" in enabled:
            run_harness_bench(
                api,
                sources,
                store,
                args.profile_id,
                plan["selection"]["harness_bench"],
                config["thinking_effort"],
            )
        if "skill_harness" in enabled:
            run_skill_harness(
                api,
                store,
                args.profile_id,
                plan["selection"]["skill_harness"],
                config["thinking_effort"],
            )
    report = build_report(store, manifest)
    print(json.dumps(report["scores"], ensure_ascii=False, indent=2))
    print(f"REPORT={store.root / 'summary.md'}")


def _preflight(args) -> None:
    profile = _find_database_profile(args.profile_id) if args.profile_id else None
    plan, _config_value, _sources = _prepare(args, profile)
    source = Path(_sources["harness_bench"])
    sys.path.insert(0, str(source / "src"))
    from harnessbench.tasks import load_tasks

    skill_validation = (
        validate_skill_harness(
            load_tasks(BENCHMARK_ROOT / "skill_harness" / "tasks")
        )
        if "skill_harness" in plan["enabled_benchmarks"]
        else None
    )
    print(
        json.dumps(
            {
                "suite": args.suite,
                "selection_hash": plan["selection_hash"],
                "skipped": plan["skipped"],
                "benchmarks": {
                    name: (
                        skill_validation
                        if name == "skill_harness"
                        else {"tasks": count, "inputs": "validated"}
                    )
                    for name, count in plan["case_counts"].items()
                    if name in plan["enabled_benchmarks"]
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def _find_database_profile(profile_id: str) -> dict:
    profile = next(
        (item for item in _database_profiles() if item["id"] == profile_id),
        None,
    )
    if profile is None:
        raise RuntimeError(f"模型配置不存在: {profile_id}")
    return profile


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ProvenAct Harness-Bench evaluation")
    parser.add_argument(
        "action",
        choices=["setup", "profiles", "plan", "preflight", "run"],
        nargs="?",
        default="plan",
    )
    parser.add_argument(
        "--suite",
        choices=["custom", "smoke", "formal", "harness_core", "skill_harness"],
        default="custom",
    )
    parser.add_argument("--profile-id")
    parser.add_argument("--run-id")
    parser.add_argument(
        "--thinking-effort",
        choices=["off", "low", "medium", "high", "xhigh", "max"],
    )
    parser.add_argument("--harness-task-ids")
    parser.add_argument("--harness-tags")
    parser.add_argument("--harness-max-cases", type=int)
    parser.add_argument("--skill-task-ids")
    parser.add_argument("--skill-tags")
    parser.add_argument("--skill-max-cases", type=int)
    return parser


def main() -> None:
    args = _parser().parse_args()
    _configure_d_drive_runtime()
    if args.action == "setup":
        print(json.dumps(setup_sources(), ensure_ascii=False, indent=2))
    elif args.action == "profiles":
        _profiles()
    elif args.action == "plan":
        profile = _find_database_profile(args.profile_id) if args.profile_id else None
        plan, _config_value, _sources = _prepare(args, profile)
        if profile:
            plan["thinking"]["target"] = resolve_thinking(
                profile, plan["thinking"]["target"]["requested"]
            )
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    elif args.action == "preflight":
        _preflight(args)
    else:
        _run(args)


if __name__ == "__main__":
    main()
