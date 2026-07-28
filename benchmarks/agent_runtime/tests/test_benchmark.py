from __future__ import annotations

from pathlib import Path

import pytest

from benchmarks.agent_runtime.scoring import (
    validate_locator,
    validate_parallel_edit,
    validate_shell_reads,
    validate_stale,
    validate_web,
)
from benchmarks.agent_runtime.spec import TASKS, benchmark_base
from benchmarks.agent_runtime.workspace import prepare_workspace, workspace_hashes


def _event(index: int, event_type: str, tool_name: str, **tool) -> dict:
    return {
        "id": index,
        "event_type": event_type,
        "created_at": f"2026-07-28T00:00:0{index}",
        "tool": {
            "tool_name": tool_name,
            "error_code": "",
            "elapsed_ms": 10,
            "parameters": [],
            "results": [],
            **tool,
        },
    }


def test_benchmark_base_requires_dedicated_directory(tmp_path: Path):
    accepted = tmp_path / "benchmarks" / "agent-runtime"
    assert benchmark_base(str(accepted)) == accepted.resolve()
    with pytest.raises(ValueError, match="benchmarks/agent-runtime"):
        benchmark_base(str(tmp_path / "other"))


def test_workspace_fixture_is_isolated_and_contains_all_tasks(tmp_path: Path):
    fixtures = Path(__file__).parents[1] / "fixtures"
    workspace = prepare_workspace(tmp_path, fixtures)

    assert (workspace / ".git").is_dir()
    assert "AGENT_RUNTIME_LOCATOR_7429" in (
        workspace / "src" / "marker.py"
    ).read_text(encoding="utf-8")
    assert {"local_locator", "web_current", "parallel_edit", "stale_sha", "plan"} <= set(
        TASKS
    )
    assert ".git" not in workspace_hashes(workspace)


def test_scoring_requires_parallel_audit_and_exact_stale_recovery(tmp_path: Path):
    (tmp_path / "alpha.txt").write_text("alpha=ready\n", encoding="utf-8")
    (tmp_path / "beta.txt").write_text("beta=ready\n", encoding="utf-8")
    events = [
        _event(1, "tool_started", "edit_file"),
        _event(2, "tool_started", "edit_file"),
        _event(3, "tool_finished", "edit_file"),
        _event(4, "tool_finished", "edit_file"),
    ]
    changes = {
        "changes": [
            {"path": "alpha.txt", "tool_name": "edit_file"},
            {"path": "beta.txt", "tool_name": "edit_file"},
        ]
    }

    assert validate_parallel_edit(
        tmp_path, {"status": "succeeded"}, events, changes
    )["passed"]

    (tmp_path / "stale.txt").write_text(
        "mode=stable\nrevision=2\n", encoding="utf-8"
    )
    stale = [
        _event(1, "tool_finished", "read_file"),
        _event(2, "tool_finished", "edit_file", error_code="RESOURCE_CHANGED"),
        _event(3, "tool_finished", "read_file"),
        _event(4, "tool_finished", "edit_file"),
    ]
    assert validate_stale(tmp_path, {"status": "succeeded"}, stale)["passed"]
    stale[3]["tool"]["error_code"] = "GUARD_EVALUATION_FAILED"
    assert not validate_stale(tmp_path, {"status": "succeeded"}, stale)["passed"]


def test_locator_accepts_precise_search_and_latest_is_not_a_placeholder():
    locator = [_event(1, "tool_finished", "search_code")]
    web = [
        _event(
            1,
            "tool_finished",
            "web_search",
            parameters=[
                {
                    "label": "查询",
                    "value": "Python 3.14 latest release version date",
                }
            ],
        )
    ]

    assert validate_locator({"status": "succeeded"}, locator)["passed"]
    assert validate_web({"status": "succeeded"}, web)["passed"]

    web[0]["tool"]["parameters"][0]["value"] = "test"
    assert not validate_web({"status": "succeeded"}, web)["passed"]


def test_shell_scoring_requires_four_active_and_exact_version():
    cases = []
    for index in range(5):
        started = _event(1, "tool_started", "shell")
        started["created_at"] = f"2026-07-28T00:00:0{index}.000000"
        finished = _event(
            2,
            "tool_finished",
            "shell",
            results=[{"label": "Shell", "value": "PowerShell 7.6.3"}],
        )
        finished["created_at"] = f"2026-07-28T00:00:1{index}.000000"
        cases.append(({"status": "succeeded"}, [started, finished]))

    result = validate_shell_reads(cases, 4, True, "7.6.3")
    assert result["passed"]
    assert not validate_shell_reads(cases, 3, True, "7.6.3")["passed"]
