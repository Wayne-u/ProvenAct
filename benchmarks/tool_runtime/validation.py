from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def _tool_events(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("tool")]


def _finished_error_codes(tools: list[dict]) -> list[str]:
    return [
        event["tool"].get("error_code") or ""
        for event in tools
        if event["event_type"] == "tool_finished"
        and event["tool"].get("error_code")
    ]


def validate_normal(
    workspace: Path,
    run: dict,
    events: list[dict],
    tasks: list[dict],
) -> dict:
    tools = _tool_events(events)
    names = [(event["tool"] or {}).get("tool_name") for event in tools]
    started = [
        event for event in tools
        if event["event_type"] == "tool_started"
        and event["tool"]["tool_name"] == "read_file"
    ]
    first_finish = next(
        (
            index for index, event in enumerate(tools)
            if event["event_type"] == "tool_finished"
            and event["tool"]["tool_name"] == "read_file"
        ),
        -1,
    )
    concurrent_read_batch = (
        len(started) >= 2
        and all(tools.index(event) < first_finish for event in started[:2])
    )
    unittest = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=workspace,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    pwsh = subprocess.run(
        [
            "pwsh",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$PSVersionTable.PSVersion.ToString()",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    error_codes = _finished_error_codes(tools)
    checks = {
        "run_succeeded": run["status"] == "succeeded",
        "concurrent_read_batch": concurrent_read_batch,
        "used_edit_file": "edit_file" in names,
        "used_background_shell": bool(tasks),
        "task_succeeded": len(tasks) == 1 and tasks[0]["status"] == "succeeded",
        "powershell_version_exact": len(tasks) == 1 and tasks[0]["shell_version"] == pwsh,
        "no_web_probe": not {"web_search", "web_fetch"} & set(names),
        "no_tool_failures": not error_codes,
        "tests_pass": unittest.returncode == 0,
    }
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "tool_names": names,
        "error_codes": error_codes,
        "powershell_version": pwsh,
        "test_output": (unittest.stdout + unittest.stderr)[-2_000:],
    }


def validate_conflict(workspace: Path, run: dict, events: list[dict]) -> dict:
    tools = _tool_events(events)
    finished = [event for event in tools if event["event_type"] == "tool_finished"]
    error_codes = _finished_error_codes(tools)
    names = [event["tool"]["tool_name"] for event in finished]
    recovery = ["read_file", "edit_file", "read_file", "edit_file", "read_file"]
    prelude = names[: -len(recovery)]
    content = (workspace / "config.txt").read_text(encoding="utf-8")
    checks = {
        "run_succeeded": run["status"] == "succeeded",
        "single_resource_conflict": error_codes == ["RESOURCE_CHANGED"],
        "bounded_discovery": prelude in ([], ["find_files"]),
        "bounded_recovery": names[-len(recovery) :] == recovery,
        "target_applied": "mode=stable" in content,
        "external_field_preserved": "revision=2" in content,
        "no_shell_or_web": not {"shell", "web_search", "web_fetch"} & set(names),
    }
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "error_codes": error_codes,
        "tool_names": names,
        "final_content": content,
    }


def write_report(path: Path, payload: dict) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
        newline="\n",
    )
