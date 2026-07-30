from __future__ import annotations

import argparse
import hashlib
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
from .selection import (
    apply_overrides,
    select_bfcl_cases,
    select_harness_tasks,
)
from .sources import setup_sources, source_lock, verify_sources
from .thinking import resolve_thinking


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


def _source_commits() -> dict[str, str]:
    return {
        name: spec["commit"]
        for name, spec in source_lock().items()
        if name != "crane"
    }


def _prepare(args) -> tuple[dict, dict, dict[str, str]]:
    sources = verify_sources()
    config = apply_overrides(_config(args.suite), args)
    enabled = set(config["enabled_benchmarks"])
    harness_source = Path(sources["harness_bench"])
    sys.path.insert(0, str(harness_source / "src"))
    from harnessbench.tasks import load_tasks

    tasks = load_tasks(harness_source / "tasks")
    harness_ids = (
        select_harness_tasks(tasks, config["harness_bench"])
        if "harness_bench" in enabled
        else []
    )
    octo_ids = (
        [
            item["instance_id"]
            for item in _select_cases(
                Path(sources["octobench_data"]), config["octobench"]
            )
        ]
        if "octobench" in enabled
        else []
    )
    bfcl_selection = (
        select_bfcl_cases(Path(sources["bfcl"]), config["bfcl"])
        if "bfcl_v4" in enabled
        else {}
    )
    config["bfcl"]["selected_ids_by_category"] = bfcl_selection
    selection = {
        "harness_bench": harness_ids,
        "octobench": octo_ids,
        "bfcl_v4": bfcl_selection,
    }
    fingerprint = hashlib.sha256(
        json.dumps(
            {
                "selection": selection,
                "thinking_effort": config["thinking_effort"],
                "judge_thinking_effort": config["judge_thinking_effort"],
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    plan = {
        "suite": args.suite,
        "enabled_benchmarks": config["enabled_benchmarks"],
        "case_counts": {
            "harness_bench": len(harness_ids),
            "octobench": len(octo_ids),
            "bfcl_v4": sum(map(len, bfcl_selection.values())),
        },
        "selection": selection,
        "selection_hash": fingerprint,
        "thinking": {
            "target": {"requested": config["thinking_effort"]},
            "judge": {"requested": config["judge_thinking_effort"]},
        },
        "source_commits": _source_commits(),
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
            }
            for row in rows
        ]


def _profiles() -> None:
    for profile in _database_profiles():
        thinking = {}
        for effort in ("off", "low", "medium", "high", "xhigh"):
            try:
                thinking[effort] = resolve_thinking(profile, effort)[
                    "effective_reasoning_effort"
                ]
            except RuntimeError:
                thinking[effort] = "unsupported"
        print(
            json.dumps(
                {
                    "id": profile["id"],
                    "name": profile["name"],
                    "provider": profile["provider"],
                    "model": profile["model"],
                    "has_api_key": profile["has_api_key"],
                    "thinking": thinking,
                },
                ensure_ascii=False,
            )
        )


def _run(args) -> None:
    plan, config, sources = _prepare(args)
    if not args.profile_id:
        raise RuntimeError("运行必须显式提供 ProfileId")
    octo_enabled = "octobench" in config["enabled_benchmarks"]
    if octo_enabled and not args.judge_profile_id:
        raise RuntimeError("运行 OctoBench 必须显式提供 JudgeProfileId")
    store = RunStore.create(args.suite, args.run_id)
    print(f"RUN_ID={store.root.name}", flush=True)
    with ExitStack() as stack:
        server = stack.enter_context(IsolatedServer(store.root))
        api = acceptance_api(server.api_root)
        stack.callback(api.close)
        target = profile_or_raise(api, args.profile_id)
        judge = (
            profile_or_raise(api, args.judge_profile_id)
            if octo_enabled
            else None
        )
        target_thinking = resolve_thinking(
            target, config["thinking_effort"]
        )
        judge_thinking = (
            resolve_thinking(judge, config["judge_thinking_effort"])
            if judge
            else {
                "requested": config["judge_thinking_effort"],
                "effective_reasoning_effort": "not_used",
                "provider_options": {},
            }
        )
        plan["thinking"] = {
            "target": target_thinking,
            "judge": judge_thinking,
        }
        manifest = {
            **plan,
            "profiles": {"target": target, "judge": judge},
        }
        manifest_path = store.root / "manifest.json"
        if manifest_path.is_file():
            previous = json.loads(manifest_path.read_text(encoding="utf-8"))
            same_run = (
                previous.get("selection_hash") == manifest["selection_hash"]
                and previous["profiles"]["target"]["id"] == args.profile_id
                and previous["profiles"]["target"]["model"] == target["model"]
                and (
                    not octo_enabled
                    or (
                        previous["profiles"]["judge"]["id"]
                        == args.judge_profile_id
                        and previous["profiles"]["judge"]["model"]
                        == judge["model"]
                    )
                )
            )
            if not same_run:
                raise RuntimeError("RunId 已绑定其他选择或模型，不能混合续跑")
        else:
            write_json(manifest_path, manifest)
        enabled = set(config["enabled_benchmarks"])
        if "harness_bench" in enabled:
            run_harness_bench(
                api,
                sources,
                store,
                args.profile_id,
                config["harness_bench"],
                config["thinking_effort"],
            )
        if "octobench" in enabled:
            run_octobench(
                api,
                sources,
                store,
                args.profile_id,
                args.judge_profile_id,
                config["octobench"],
                config["thinking_effort"],
                config["judge_thinking_effort"],
            )
        if "bfcl_v4" in enabled:
            run_bfcl(
                sources,
                store,
                args.profile_id,
                config["bfcl"],
                target_thinking["provider_options"],
            )
    report = build_report(store, manifest)
    print(json.dumps(report["scores"], ensure_ascii=False, indent=2))
    print(f"REPORT={store.root / 'summary.md'}")


def main() -> None:
    parser = argparse.ArgumentParser(description="LocalRAG harness evaluation")
    parser.add_argument(
        "action", choices=["setup", "profiles", "plan", "run"], nargs="?", default="plan"
    )
    parser.add_argument(
        "--suite", choices=["custom", "smoke", "formal"], default="custom"
    )
    parser.add_argument("--profile-id")
    parser.add_argument("--judge-profile-id")
    parser.add_argument("--run-id")
    parser.add_argument("--benchmarks")
    parser.add_argument(
        "--thinking-effort",
        choices=["off", "low", "medium", "high", "xhigh"],
    )
    parser.add_argument(
        "--judge-thinking-effort",
        choices=["off", "low", "medium", "high", "xhigh"],
    )
    parser.add_argument("--harness-task-ids")
    parser.add_argument("--harness-tags")
    parser.add_argument("--harness-max-cases", type=int)
    parser.add_argument("--octo-categories")
    parser.add_argument("--octo-case-ids")
    parser.add_argument("--octo-max-per-category", type=int)
    parser.add_argument("--octo-max-conflicts", type=int)
    parser.add_argument("--bfcl-categories")
    parser.add_argument("--bfcl-case-ids")
    parser.add_argument("--bfcl-cases-per-category", type=int)
    args = parser.parse_args()
    _configure_d_drive_runtime()
    if args.action == "setup":
        print(json.dumps(setup_sources(), ensure_ascii=False, indent=2))
        print(f"BFCL_PYTHON={setup_runtime()}")
    elif args.action == "profiles":
        _profiles()
    elif args.action == "plan":
        plan, _config_value, _sources = _prepare(args)
        if args.profile_id:
            profiles = {
                item["id"]: item for item in _database_profiles()
            }
            target = profiles.get(args.profile_id)
            if target is None:
                raise RuntimeError(f"模型配置不存在: {args.profile_id}")
            plan["thinking"]["target"] = resolve_thinking(
                target,
                plan["thinking"]["target"]["requested"],
            )
        if args.judge_profile_id:
            profiles = {
                item["id"]: item for item in _database_profiles()
            }
            judge = profiles.get(args.judge_profile_id)
            if judge is None:
                raise RuntimeError(
                    f"Judge 模型配置不存在: {args.judge_profile_id}"
                )
            plan["thinking"]["judge"] = resolve_thinking(
                judge,
                plan["thinking"]["judge"]["requested"],
            )
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        _run(args)


if __name__ == "__main__":
    main()
