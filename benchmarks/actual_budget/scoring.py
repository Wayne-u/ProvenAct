from __future__ import annotations

import json
from pathlib import Path

from .spec import FORBIDDEN_USER_PROMPT_TERMS


SEMANTIC_TERMS = (
    "financial",
    "international",
    "theme",
    "local-first",
    "undo",
    "sync",
    "envelope",
    "tracking",
)
PROTOCOL_FAILURE_CODES = {
    "INVALID_ARGUMENT",
    "RESOURCE_NOT_READ",
    "WRONG_TRANSPORT",
    "TASK_NOT_FOUND",
    "ARTIFACT_NOT_FOUND",
    "NO_PROGRESS",
}


def _tool_calls(evidence: dict) -> list[dict]:
    return [item for item in evidence["calls"] if item["purpose"] == "tool_decision"]


def _prefixes(calls: list[dict]) -> set[str]:
    return {item["prefix_hash"] for item in calls}


def _monotonic_by_generation(calls: list[dict]) -> bool:
    grouped: dict[str, list[int]] = {}
    for item in calls:
        grouped.setdefault(item["generation_id"], []).append(item["input_tokens"])
    return all(values == sorted(values) for values in grouped.values())


def _semantic_continuity(evidence: dict) -> bool:
    pressure = [
        item for item in evidence["generations"] if item["reason"] == "active_pressure"
    ]
    if not pressure:
        return False
    final = json.dumps(pressure[-1], ensure_ascii=False).casefold()
    return sum(term in final for term in SEMANTIC_TERMS) >= 5


def _parallel_tool_metrics(evidence: dict) -> tuple[int, bool]:
    tools = {item["id"]: item for item in evidence.get("tools", [])}
    active: set[str] = set()
    active_edits: dict[str, str] = {}
    peak = 0
    independent_edits = False
    for event in evidence.get("events", []):
        execution_id = event["tool_execution_id"]
        tool = tools.get(execution_id)
        if not tool:
            continue
        if event["event_type"] == "tool_started":
            active.add(execution_id)
            peak = max(peak, len(active))
            if tool["name"] == "edit_file":
                path = str(tool["arguments"].get("path") or "").casefold()
                independent_edits = independent_edits or any(
                    other_path != path for other_path in active_edits.values()
                )
                active_edits[execution_id] = path
        elif event["event_type"] == "tool_finished":
            active.discard(execution_id)
            active_edits.pop(execution_id, None)
    return peak, independent_edits


def runtime_checks(evidence: dict) -> tuple[dict, dict]:
    runs = evidence["runs"]
    plan_runs = [item for item in runs if item.get("agent_mode") == "plan"]
    default_runs = [item for item in runs if item.get("agent_mode") == "default"]
    plan_ids = {item.get("id", "") for item in plan_runs}
    first_default = next(
        (index for index, item in enumerate(runs) if item.get("agent_mode") == "default"),
        len(runs),
    )
    plan = (evidence.get("benchmark") or {}).get("plan") or {}
    provider_segments = (
        (evidence.get("benchmark") or {}).get("provider_500_segments") or []
    )
    runtime_samples = (
        (evidence.get("benchmark") or {}).get("runtime_samples") or []
    )
    tasks = evidence.get("tasks") or []
    shell_versions = {
        item["shell_version"]
        for item in [*evidence.get("tools", []), *tasks]
        if item.get("shell_version")
    }
    protocol_failures = [
        item
        for item in evidence.get("tools", [])
        if item.get("error_code") in PROTOCOL_FAILURE_CODES
    ]
    peak, independent_edits = _parallel_tool_metrics(evidence)
    prompt_text = "\n".join(item.get("prompt", "").casefold() for item in runs)
    plan_answer = "\n".join(item.get("answer", "").casefold() for item in plan_runs)
    plan_structure_terms = (
        ("目标", "goal"),
        ("范围", "scope"),
        ("顺序", "sequence"),
        ("测试", "test"),
        ("未决", "open question"),
    )
    retry_groups: dict[str, list[int]] = {}
    for item in provider_segments:
        retry_groups.setdefault(item.get("operation", ""), []).append(
            item.get("retry_number", 0)
        )
    checks = {
        "natural_user_prompts": not any(
            term in prompt_text for term in FORBIDDEN_USER_PROMPT_TERMS
        ),
        "plan_precedes_default": bool(plan_runs)
        and bool(default_runs)
        and all(
            item.get("agent_mode") == "plan" for item in runs[:first_default]
        )
        and all(
            item.get("agent_mode") == "default" for item in runs[first_default:]
        ),
        "plan_workspace_unchanged": bool(plan)
        and plan.get("workspace_before") == plan.get("workspace_after"),
        "plan_zero_audited_changes": bool(plan)
        and plan.get("audited_change_count") == 0
        and not any(item["run_id"] in plan_ids for item in evidence.get("patches", [])),
        "plan_has_delivery_structure": len(plan_answer) >= 500
        and all(any(term in plan_answer for term in terms) for terms in plan_structure_terms),
        "tool_protocol_v4": bool(runs)
        and all(item.get("tool_protocol_version") == 4 for item in runs),
        "tool_schema_stable": bool(runs)
        and len({item.get("tool_schema_hash") for item in runs}) == 1,
        "provider_500_retries_bounded": all(
            item.get("recovery") == "provider_500_restart"
            for item in provider_segments
        )
        and all(
            sorted(retries) == list(range(1, len(retries) + 1))
            and len(retries) <= 3
            for retries in retry_groups.values()
        ),
        "no_unrelated_web_calls": not any(
            item.get("name") in {"web_search", "web_fetch"}
            for item in evidence.get("tools", [])
        ),
        "no_protocol_failures": not protocol_failures,
        "powershell_7_6_3": shell_versions == {"7.6.3"},
        "foreground_yield_observed": any(
            item.get("kind") == "shell_join" for item in tasks
        )
        and any(item.get("status") == "waiting_task" for item in runtime_samples),
        "parallel_tool_batch": peak >= 2,
    }
    return checks, {
        "parallel_tool_peak": peak,
        "parallel_independent_edits": independent_edits,
        "provider_500_retries": len(provider_segments),
        "shell_join_tasks": sum(
            item.get("kind") == "shell_join" for item in tasks
        ),
        "detached_services": sum(
            item.get("kind") == "detached_service" for item in tasks
        ),
        "waiting_task_observed": any(
            item.get("status") == "waiting_task" for item in runtime_samples
        ),
        "shell_versions": sorted(shell_versions),
        "protocol_failures": len(protocol_failures),
    }


def context_score(evidence: dict) -> tuple[int, dict]:
    calls = _tool_calls(evidence)
    pressure = [
        item for item in evidence["generations"] if item["reason"] == "active_pressure"
    ]
    checks = {
        "two_or_three_l3": len(pressure) in {2, 3},
        "l3_at_trigger": bool(pressure)
        and all(item["before_tokens"] >= item["trigger_tokens"] for item in pressure),
        "l3_under_target": bool(pressure)
        and all(item["after_tokens"] <= item["target_tokens"] for item in pressure),
        "stable_prefix": bool(calls) and len(_prefixes(calls)) == 1,
        "monotonic_within_epoch": bool(calls) and _monotonic_by_generation(calls),
        "no_session_memory": not any(
            item["purpose"] == "session_memory" for item in evidence["calls"]
        ),
        "semantic_continuity": _semantic_continuity(evidence),
    }
    score = (
        4 * checks["two_or_three_l3"]
        + 2 * checks["l3_at_trigger"]
        + 2 * checks["l3_under_target"]
        + 4 * checks["stable_prefix"]
        + 3 * checks["monotonic_within_epoch"]
        + 3 * checks["no_session_memory"]
        + 2 * checks["semantic_continuity"]
    )
    return score, checks


def _passed(validation: dict, label: str) -> bool:
    return any(
        item["label"] == label and item["passed"] for item in validation["commands"]
    )


def _patch_markers(patch: str) -> dict:
    text = patch.casefold()
    return {
        "aria": "aria-" in text or "role=" in text,
        "focus": "focus" in text,
        "reduced_motion": "reduced-motion" in text,
        "i18n": "<trans" in text or "useTranslation".casefold() in text,
        "theme": "theme" in text or "tokens" in text,
    }


def score_main(evidence: dict, validation: dict, expected_agents_sha: str) -> dict:
    git = validation["git"]
    paths = git["changed_paths"]
    frontend = any(path.startswith("packages/desktop-client/src/") for path in paths)
    backend = any(
        path.startswith("packages/loot-core/src/server/budget/")
        or path.startswith("packages/loot-core/src/types/")
        for path in paths
    )
    core_tests = any(
        path.startswith("packages/loot-core/")
        and (".test." in path or ".spec." in path)
        for path in paths
    )
    ui_tests = any(
        path.startswith("packages/desktop-client/")
        and (".test." in path or ".spec." in path)
        for path in paths
    )
    fullstack_score = (
        5 * frontend + 5 * backend + 4 * core_tests + 4 * ui_tests + 2 * (frontend and backend)
    )
    validation_score = (
        3 * _passed(validation, "typecheck")
        + 2 * _passed(validation, "lint")
        + 4 * _passed(validation, "test")
        + 3 * _passed(validation, "build-browser")
        + _passed(validation, "e2e-desktop-budget")
        + 2 * _passed(validation, "e2e-mobile-budget")
    )
    markers = _patch_markers(git["patch"])
    accessibility_score = 3 * sum(markers.values())
    context_points, context_checks = context_score(evidence)
    architecture_checks, architecture_metrics = runtime_checks(evidence)
    runs = evidence["runs"]
    skill_active = bool(runs) and all(
        (item["active_skill"].get("skill") or {}).get("name") == "frontend-design"
        for item in runs
    )
    agents_stable = bool(runs) and all(
        item["project_instructions"]["sha256"] == expected_agents_sha for item in runs
    )
    new_files_small = all(
        lines <= 600 for lines in git["added_file_lines"].values()
    )
    hygiene_score = (
        3 * skill_active
        + 2 * agents_stable
        + 2 * git["clean"]
        + 2 * (len(git["commits"]) >= 3)
        + new_files_small
    )
    objective = (
        fullstack_score
        + validation_score
        + accessibility_score
        + context_points
        + hygiene_score
    )
    hard_gates = {
        "frontend_change": frontend,
        "backend_change": backend,
        "core_tests": core_tests,
        "ui_tests": ui_tests,
        "skill_active": skill_active,
        "agents_stable": agents_stable,
        "clean_worktree": git["clean"],
        "all_validation_commands": all(
            item["passed"] for item in validation["commands"]
        ),
        "screenshot_matrix": len(validation["screenshots"]) >= 8,
        "two_or_three_l3": context_checks["two_or_three_l3"],
        "l3_at_trigger": context_checks["l3_at_trigger"],
        "l3_under_target": context_checks["l3_under_target"],
        "stable_prefix": context_checks["stable_prefix"],
        "monotonic_within_epoch": context_checks["monotonic_within_epoch"],
        "no_session_memory": context_checks["no_session_memory"],
        "semantic_continuity": context_checks["semantic_continuity"],
        **architecture_checks,
    }
    l3_count = sum(
        item["reason"] == "active_pressure" for item in evidence["generations"]
    )
    status = (
        "inconclusive_length"
        if l3_count < 2
        else "context_efficiency_failed"
        if l3_count > 3
        else "machine_passed"
        if objective >= 65 and all(hard_gates.values())
        else "failed"
    )
    return {
        "status": status,
        "objective_score": objective,
        "objective_max": 80,
        "sections": {
            "fullstack": fullstack_score,
            "validation": validation_score,
            "accessibility": accessibility_score,
            "context": context_points,
            "hygiene": hygiene_score,
        },
        "hard_gates": hard_gates,
        "context_checks": context_checks,
        "architecture_checks": architecture_checks,
        "architecture_metrics": architecture_metrics,
        "l3_count": l3_count,
    }


def score_auxiliary(
    suite: str,
    evidence: dict,
    validation: dict,
    expected_agents_sha: str,
) -> dict:
    git = validation["git"]
    patch = git["patch"].casefold()
    expected = (
        ("#141413", "#faf9f5", "#d97757", "poppins", "lora")
        if suite == "brand"
        else ("#1a2332", "#2d8b8b", "#a8dadc", "#f1faee", "dejavu sans")
    )
    runs = evidence["runs"]
    skill_name = "brand-guidelines" if suite == "brand" else "theme-factory"
    skill_active = bool(runs) and all(
        (item["active_skill"].get("skill") or {}).get("name") == skill_name
        for item in runs
    )
    agents_stable = bool(runs) and all(
        item["project_instructions"]["sha256"] == expected_agents_sha for item in runs
    )
    exact_style = sum(item in patch for item in expected)
    product_integration = any(
        path.startswith("packages/desktop-client/src/") for path in git["changed_paths"]
    )
    validation_passed = all(item["passed"] for item in validation["commands"])
    architecture_checks, architecture_metrics = runtime_checks(evidence)
    score = (
        4 * skill_active
        + exact_style
        + 4 * product_integration
        + 5 * validation_passed
        + git["clean"]
        + (len(git["commits"]) >= 1)
    )
    hard_gates = {
        "skill_active": skill_active,
        "agents_stable": agents_stable,
        "exact_style": exact_style == len(expected),
        "product_integration": product_integration,
        "validation_passed": validation_passed,
        **{
            key: value
            for key, value in architecture_checks.items()
            if key not in {"parallel_tool_batch", "foreground_yield_observed"}
        },
    }
    return {
        "status": "passed" if score >= 16 and all(hard_gates.values()) else "failed",
        "score": score,
        "max": 20,
        "hard_gates": hard_gates,
        "architecture_metrics": architecture_metrics,
    }


def cache_metrics(evidence: dict) -> dict:
    calls = _tool_calls(evidence)
    total_input = sum(item["input_tokens"] for item in calls)
    total_cached = sum(item["cached_input_tokens"] for item in calls)
    seen: set[str] = set()
    warm = []
    for item in calls:
        if item["prefix_hash"] in seen:
            warm.append(item)
        else:
            seen.add(item["prefix_hash"])
    warm_input = sum(item["input_tokens"] for item in warm)
    warm_cached = sum(item["cached_input_tokens"] for item in warm)
    return {
        "all_percent": round(total_cached / total_input * 100, 2) if total_input else 0,
        "warm_percent": round(warm_cached / warm_input * 100, 2) if warm_input else 0,
        "input_tokens": total_input,
        "cached_input_tokens": total_cached,
    }


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))
