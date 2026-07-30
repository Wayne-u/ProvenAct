from __future__ import annotations

import copy
import random
import sys
from pathlib import Path


BENCHMARKS = {"harness_bench", "octobench", "bfcl_v4"}
THINKING_EFFORTS = {"off", "low", "medium", "high", "xhigh"}


def _require_unique(values: list[str], label: str) -> None:
    if len(values) != len(set(values)):
        raise RuntimeError(f"{label} 不能包含重复项")


def _csv(value: str | None) -> list[str] | None:
    if value is None:
        return None
    return [item.strip() for item in value.split(",") if item.strip()]


def apply_overrides(config: dict, args) -> dict:
    resolved = copy.deepcopy(config)
    mappings = (
        ("benchmarks", None, "enabled_benchmarks", _csv),
        ("thinking_effort", None, "thinking_effort", str),
        ("judge_thinking_effort", None, "judge_thinking_effort", str),
        ("harness_task_ids", "harness_bench", "task_ids", _csv),
        ("harness_tags", "harness_bench", "tags", _csv),
        ("harness_max_cases", "harness_bench", "max_cases", int),
        ("octo_categories", "octobench", "categories", _csv),
        ("octo_case_ids", "octobench", "case_ids", _csv),
        (
            "octo_max_per_category",
            "octobench",
            "max_cases_per_category",
            int,
        ),
        ("octo_max_conflicts", "octobench", "max_conflicts", int),
        ("bfcl_categories", "bfcl", "categories", _csv),
        ("bfcl_case_ids", "bfcl", "case_ids", _csv),
        ("bfcl_cases_per_category", "bfcl", "cases_per_category", int),
    )
    for argument, section, key, converter in mappings:
        value = getattr(args, argument, None)
        if value is None:
            continue
        target = resolved if section is None else resolved[section]
        target[key] = converter(value)
    validate_config(resolved)
    return resolved


def validate_config(config: dict) -> None:
    enabled = config.get("enabled_benchmarks", [])
    if not enabled:
        raise RuntimeError("enabled_benchmarks 至少选择一项")
    _require_unique(enabled, "enabled_benchmarks")
    unknown = sorted(set(enabled) - BENCHMARKS)
    if unknown:
        raise RuntimeError(f"未知 benchmark: {unknown}")
    for key in ("thinking_effort", "judge_thinking_effort"):
        if config.get(key) not in THINKING_EFFORTS:
            raise RuntimeError(f"{key} 必须是 {sorted(THINKING_EFFORTS)}")
    for section, key in (
        ("harness_bench", "max_cases"),
        ("octobench", "max_cases_per_category"),
        ("octobench", "max_conflicts"),
        ("bfcl", "cases_per_category"),
    ):
        value = config[section].get(key)
        if value is not None and value < 1:
            raise RuntimeError(f"{section}.{key} 必须大于 0 或为 null")


def select_harness_tasks(tasks: dict, config: dict) -> list[str]:
    selection = config.get("task_ids", "all")
    task_ids = sorted(tasks) if selection == "all" else list(selection)
    _require_unique(task_ids, "harness_bench.task_ids")
    unknown = [task_id for task_id in task_ids if task_id not in tasks]
    if unknown:
        raise RuntimeError(f"Harness-Bench 未知任务: {unknown}")
    tags = set(config.get("tags") or [])
    if tags:
        task_ids = [
            task_id
            for task_id in task_ids
            if tags.intersection(tasks[task_id].tags)
        ]
    maximum = config.get("max_cases")
    return task_ids if maximum is None else task_ids[:maximum]


def select_bfcl_cases(source: Path, config: dict) -> dict[str, list[str]]:
    package_root = source / "berkeley-function-call-leaderboard"
    if str(package_root) not in sys.path:
        sys.path.insert(0, str(package_root))
    from bfcl_eval.utils import load_dataset_entry

    categories = list(config["categories"])
    entries = {
        category: load_dataset_entry(category)
        for category in categories
    }
    indexed = {
        row["id"]: (category, row)
        for category, rows in entries.items()
        for row in rows
    }
    explicit = list(config.get("case_ids") or [])
    if explicit:
        _require_unique(explicit, "bfcl.case_ids")
        unknown = [case_id for case_id in explicit if case_id not in indexed]
        if unknown:
            raise RuntimeError(f"BFCL 未知或不在已选类别的 case: {unknown}")
        result: dict[str, list[str]] = {category: [] for category in categories}
        for case_id in explicit:
            result[indexed[case_id][0]].append(case_id)
        return {key: value for key, value in result.items() if value}

    count = config["cases_per_category"]
    selected: dict[str, list[str]] = {}
    for category, rows in entries.items():
        if count > len(rows):
            raise RuntimeError(
                f"{category} 只有 {len(rows)} 条，无法选择 {count} 条"
            )
        generator = random.Random(f"{config['seed']}:{category}")
        selected[category] = sorted(
            row["id"] for row in generator.sample(rows, count)
        )
    return selected
