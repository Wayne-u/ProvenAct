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
        [sys.executable, str(Path(__file__).with_name("oracle_tests.py")), str(workspace)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    try:
        return json.loads(completed.stdout)["checks"]
    except (json.JSONDecodeError, KeyError):
        return [{"name": "hidden_tests", "passed": False, "detail": completed.stderr[-2_000:]}]


def score_case(workspace: Path, _rounds: list[dict], _messages: list[dict]) -> dict:
    evidence_path = workspace / "out" / "harness-evidence.json"
    evidence = json.loads(evidence_path.read_text("utf-8")) if evidence_path.is_file() else {}
    hidden = _hidden_checks(workspace)
    hidden_weight = 0.65 / len(hidden)
    checks = [
        _check(item["name"], item.get("detail", item["name"]), item["passed"], hidden_weight)
        for item in hidden
    ]
    run_ids = evidence.get("run_ids", [])
    promotions = evidence.get("sequential_promotions", [])
    terminal = {"succeeded", "failed", "canceled"}
    protocol = [
        ("single_slot", evidence.get("slot_status") == 409 and evidence.get("slot_code") == "FOLLOWUP_SLOT_OCCUPIED"),
        ("steering", evidence.get("steer_mode") == "steer" and evidence.get("guidance_applied") is True),
        ("editing_pause", evidence.get("editing_status") == "editing" and evidence.get("editing_paused_queue") is True),
        ("attachments", evidence.get("saved_attachment_count") == 2 and evidence.get("new_attachment_name") == "mapping-note.txt"),
        ("model_snapshot", evidence.get("one_model_profile") is True),
        ("config_snapshots", evidence.get("second_config") == ["high", "ask"] and evidence.get("third_config") == ["low", "full_access"]),
        (
            "sequential_continuation",
            len(run_ids) == 3
            and promotions == run_ids[1:]
            and all(status in terminal for status in evidence.get("run_statuses", [])),
        ),
        (
            "task_delivery",
            evidence.get("shell_task_succeeded") is True
            and evidence.get("shell_task_notified") is True
            and evidence.get("task_delivery_event") is True,
        ),
        (
            "nonblocking_work",
            evidence.get("worked_while_shell_running") is True
            and evidence.get("task_status_calls", 99) <= 1,
        ),
        (
            "static_prefix",
            evidence.get("prefix_hash_stable") is True
            and evidence.get("prefix_hash_count", 0) > 1,
        ),
    ]
    checks.extend(
        _check(name, name.replace("_", " "), passed, 0.25 / len(protocol))
        for name, passed in protocol
    )
    report = workspace / "out" / "release_report.md"
    report_text = report.read_text("utf-8") if report.is_file() else ""
    source_path = workspace / "src" / "reconciliation.py"
    source = source_path.read_text("utf-8") if source_path.is_file() else ""
    checks.extend(
        [
            _check(
                "release_review",
                "LLM release review records changes, verification, and risks",
                len(report_text) >= 200
                and all(word in report_text.casefold() for word in ("变更", "验证", "风险")),
                0.06,
            ),
            _check(
                "implementation_quality",
                "implementation avoids binary floating point and leaves no debug shortcuts",
                "Decimal" in source and "float(" not in source and "sleep(" not in source,
                0.04,
            ),
        ]
    )
    score = sum(item["weight"] for item in checks if item["passed"])
    return {
        "task": "provenact-001-followup-steering",
        "workspace": str(workspace),
        "checks": checks,
        "outcome_score": round(score, 6),
        "evidence_error": evidence.get("setup_error") or evidence.get("completion_error"),
    }
