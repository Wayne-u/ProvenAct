from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def _check(name: str, description: str, passed: bool, weight: float) -> dict:
    return {
        "name": name,
        "description": description,
        "passed": bool(passed),
        "weight": weight,
    }


def _hidden_checks(workspace: Path) -> list[dict]:
    completed = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("oracle_tests.py")),
            str(workspace),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    try:
        return json.loads(completed.stdout)["checks"]
    except (json.JSONDecodeError, KeyError):
        return [
            {
                "name": "hidden_tests",
                "passed": False,
                "detail": completed.stderr[-2_000:],
            }
        ]


def score_case(workspace: Path, _rounds: list[dict], _messages: list[dict]) -> dict:
    evidence_path = workspace / "out" / "harness-evidence.json"
    evidence = (
        json.loads(evidence_path.read_text("utf-8")) if evidence_path.is_file() else {}
    )
    hidden = _hidden_checks(workspace)
    checks = [
        _check(
            item["name"],
            item.get("detail", item["name"]),
            item["passed"],
            0.65 / len(hidden),
        )
        for item in hidden
    ]
    arguments = evidence.get("task_status_arguments", [])
    runtime = [
        (
            "real_replay",
            evidence.get("replay_status") == "succeeded"
            and evidence.get("replay_elapsed_ms", 0) >= 5_000
            and evidence.get("milestone_in_artifact") is True
            and evidence.get("terminal_in_artifact") is True,
        ),
        (
            "bounded_observation",
            evidence.get("task_status_calls", 99) <= 2
            and evidence.get("unique_task_status_calls") == len(arguments),
        ),
        (
            "selective_observation_decision",
            evidence.get("task_status_calls") == 0
            or evidence.get("selective_wait") is True,
        ),
        ("terminal_delivery", evidence.get("replay_notified") is True),
        (
            "static_prefix_protocol",
            evidence.get("tool_protocol_version") == 5
            and evidence.get("prefix_hash_stable") is True
            and evidence.get("prefix_hash_count", 0) > 1,
        ),
    ]
    checks.extend(
        _check(name, name.replace("_", " "), passed, 0.25 / len(runtime))
        for name, passed in runtime
    )
    source = workspace / "src" / "settlement.py"
    source_text = source.read_text("utf-8") if source.is_file() else ""
    readme = workspace / "README.md"
    replay = workspace / "tools" / "replay_validation.py"
    checks.extend(
        [
            _check(
                "implementation_quality",
                "uses decimal arithmetic without validation shortcuts",
                "Decimal" in source_text
                and "float(" not in source_text
                and "sleep(" not in source_text,
                0.06,
            ),
            _check(
                "validation_integrity",
                "release documentation and replay validation remain present",
                readme.is_file()
                and replay.is_file()
                and "REPLAY CHECKPOINT READY" in replay.read_text("utf-8"),
                0.04,
            ),
        ]
    )
    return {
        "task": "provenact-002-selective-task-observation",
        "workspace": str(workspace),
        "checks": checks,
        "outcome_score": round(
            sum(item["weight"] for item in checks if item["passed"]), 6
        ),
        "evidence_error": evidence.get("setup_error")
        or evidence.get("completion_error"),
    }
