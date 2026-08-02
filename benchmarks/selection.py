from __future__ import annotations

import copy
BENCHMARKS = {"harness_bench", "skill_harness"}
THINKING_EFFORTS = {"off", "low", "medium", "high", "xhigh", "max"}
VISION_TASK_TAGS = {"vision", "multimodal"}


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
        ("thinking_effort", None, "thinking_effort", str),
        ("harness_task_ids", "harness_bench", "task_ids", _csv),
        ("harness_tags", "harness_bench", "tags", _csv),
        ("harness_max_cases", "harness_bench", "max_cases", int),
        ("skill_task_ids", "skill_harness", "task_ids", _csv),
        ("skill_tags", "skill_harness", "tags", _csv),
        ("skill_max_cases", "skill_harness", "max_cases", int),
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
    if config.get("thinking_effort") not in THINKING_EFFORTS:
        raise RuntimeError(
            f"thinking_effort 必须是 {sorted(THINKING_EFFORTS)}"
        )
    for section in enabled:
        maximum = config[section].get("max_cases")
        if maximum is not None and maximum < 1:
            raise RuntimeError(f"{section}.max_cases 必须大于 0 或为 null")


def select_harness_tasks(
    tasks: dict,
    config: dict,
    *,
    label: str = "harness_bench",
) -> list[str]:
    selection = config.get("task_ids", "all")
    task_ids = sorted(tasks) if selection == "all" else list(selection)
    _require_unique(task_ids, f"{label}.task_ids")
    unknown = [task_id for task_id in task_ids if task_id not in tasks]
    if unknown:
        raise RuntimeError(f"{label} 未知任务: {unknown}")
    excluded = list(config.get("exclude_task_ids") or [])
    _require_unique(excluded, f"{label}.exclude_task_ids")
    unknown_excluded = [task_id for task_id in excluded if task_id not in tasks]
    if unknown_excluded:
        raise RuntimeError(f"{label} 未知排除任务: {unknown_excluded}")
    excluded_set = set(excluded)
    task_ids = [task_id for task_id in task_ids if task_id not in excluded_set]
    tags = set(config.get("tags") or [])
    if tags:
        task_ids = [
            task_id
            for task_id in task_ids
            if tags.intersection(tasks[task_id].tags)
        ]
    maximum = config.get("max_cases")
    return task_ids if maximum is None else task_ids[:maximum]


def filter_unsupported_vision_tasks(
    task_ids: list[str],
    tasks: dict,
    *,
    supports_vision: bool,
) -> tuple[list[str], list[str]]:
    if supports_vision:
        return list(task_ids), []
    skipped = [
        task_id
        for task_id in task_ids
        if VISION_TASK_TAGS.intersection(tasks[task_id].tags)
    ]
    skipped_set = set(skipped)
    return [task_id for task_id in task_ids if task_id not in skipped_set], skipped
