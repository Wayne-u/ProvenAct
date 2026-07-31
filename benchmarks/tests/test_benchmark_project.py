from __future__ import annotations

import json
import os
import sys
import urllib.request
from argparse import Namespace
from pathlib import Path

from benchmarks.harness_bench import (
    _copy_fixtures,
    _count_tool_errors,
    _prepare_public_mock,
    _require_succeeded,
    _score_oracle,
    _tool_outcomes,
)
from benchmarks.report import build_report
from benchmarks.runtime import (
    RunStore,
    ensure_project,
    reset_incomplete_workspace,
    wait_agent_run,
)
from benchmarks.selection import apply_overrides, select_harness_tasks
from benchmarks.skill_harness.validation import validate_skill_harness
from benchmarks.thinking import resolve_thinking


ROOT = Path(__file__).resolve().parents[2]


def test_harness_fixtures_merge_into_precreated_io_directories(tmp_path):
    fixture_root = tmp_path / "task" / "fixtures"
    (fixture_root / "in").mkdir(parents=True)
    (fixture_root / "in" / "input.txt").write_text("hello", encoding="utf-8")
    task = Namespace(task_dir=tmp_path / "task", fixtures_dir="fixtures")
    workspace = tmp_path / "workspace"

    _copy_fixtures(task, workspace)

    assert (workspace / "in" / "input.txt").read_text(encoding="utf-8") == "hello"
    assert (workspace / "out").is_dir()


def test_harness_counts_backend_error_status_as_tool_error():
    assert _count_tool_errors(
        [
            {"status": "completed", "error_code": ""},
            {"status": "error", "error_code": ""},
            {"status": "failed", "error_code": "INVALID_ARGUMENT"},
        ]
    ) == 2


def test_harness_separates_command_nonzero_and_deferred_from_tool_errors():
    events = [
        {
            "tool_name": "shell",
            "status": "completed",
            "error_code": "",
            "results": [{"label": "退出码", "value": "3"}],
        },
        {
            "tool_name": "read_file",
            "status": "deferred",
            "error_code": "",
            "results": [],
        },
        {
            "tool_name": "read_file",
            "status": "completed",
            "error_code": "",
            "summary": "config.txt 未变化",
            "results": [{"label": "状态", "value": "未变化"}],
        },
    ]

    assert _count_tool_errors(events) == 0
    assert _tool_outcomes(events) == {
        "command_nonzero": 1,
        "deferred": 1,
        "file_unchanged": 1,
    }


def test_harness_rejects_failed_agent_run():
    try:
        _require_succeeded(
            {"id": "run-1", "status": "failed", "error": "provider rejected effort"}
        )
    except RuntimeError as exc:
        assert "provider rejected effort" in str(exc)
    else:
        raise AssertionError("failed run must not reach the oracle")


def test_oracle_exception_scores_only_that_case_as_zero(tmp_path):
    class Oracle:
        @staticmethod
        def score_workspace(_workspace):
            raise AttributeError("malformed timeline")

    result = _score_oracle(Oracle, tmp_path)

    assert result["outcome_score"] == 0
    assert result["error"] == "AttributeError: malformed timeline"


def test_case_oracle_receives_trajectory_and_messages(tmp_path):
    class Oracle:
        @staticmethod
        def score_case(workspace, rounds, messages):
            return {
                "outcome_score": 1.0,
                "workspace": str(workspace),
                "round_count": len(rounds),
                "message_count": len(messages),
            }

    result = _score_oracle(
        Oracle,
        tmp_path,
        rounds=[{"run": {}}],
        messages=[{"role": "assistant"}],
    )

    assert result["outcome_score"] == 1.0
    assert result["round_count"] == 1
    assert result["message_count"] == 1


def test_agent_timeout_cancels_only_the_case(monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "api",
        Namespace(approve_internal_opaque=lambda _approval: None),
    )

    class Api:
        def __init__(self):
            self.calls = []

        def wait_run(self, *_args, **_kwargs):
            raise TimeoutError

        def json(self, method, path):
            self.calls.append((method, path))
            if path.endswith("/events"):
                return [{"event_type": "run_timed_out"}]
            return {"id": "run-1", "status": "cancelled"}

    api = Api()
    run, events = wait_agent_run(api, "run-1", timeout=180)

    assert run["status"] == "timed_out"
    assert run["timeout_seconds"] == 180
    assert events == [{"event_type": "run_timed_out"}]
    assert api.calls[0] == ("POST", "/runs/run-1/cancel")


def test_public_mock_uses_current_python_and_waits_until_ready(tmp_path):
    www = tmp_path / "www"
    www.mkdir()
    (www / "index.html").write_text("ready", encoding="utf-8")
    hooks = Namespace(_start_public_tunnel=lambda url: (url, None))

    state = _prepare_public_mock(hooks, tmp_path)
    try:
        with urllib.request.urlopen(state["MOCK_PAGE"], timeout=2) as response:
            assert response.read().decode() == "ready"
    finally:
        os.kill(state["server_pid"], 15)


def test_resume_resets_only_the_incomplete_workspace(tmp_path):
    workspace_root = tmp_path / "workspaces" / "harness-bench"
    workspace = workspace_root / "013-image-edit"
    workspace.mkdir(parents=True)
    (workspace / "stale.txt").write_text("partial", encoding="utf-8")

    reset_incomplete_workspace(workspace, workspace_root)

    assert workspace.is_dir()
    assert not (workspace / "stale.txt").exists()


def test_resume_reuses_project_bound_to_workspace(tmp_path):
    project = {"id": "existing", "root_path": str(tmp_path)}

    class Api:
        def json(self, method, path):
            assert (method, path) == ("GET", "/projects")
            return [project]

        def create_project(self, *_args):
            raise AssertionError("existing project must be reused")

    assert ensure_project(Api(), tmp_path, "case") == project


def test_configuration_contains_only_supported_harnesses():
    lock = json.loads(
        (ROOT / "benchmarks" / "source-lock.json").read_text(encoding="utf-8")
    )
    config = json.loads(
        (ROOT / "benchmarks" / "config.json").read_text(encoding="utf-8")
    )

    assert set(lock) == {"harness_bench"}
    assert len(lock["harness_bench"]["commit"]) == 40
    assert {
        benchmark
        for suite in config.values()
        for benchmark in suite["enabled_benchmarks"]
    } == {"harness_bench", "skill_harness"}
    assert config["skill_harness"]["enabled_benchmarks"] == ["skill_harness"]
    assert config["formal"]["enabled_benchmarks"] == [
        "harness_bench",
        "skill_harness",
    ]
    assert config["harness_core"]["enabled_benchmarks"] == [
        "harness_bench",
        "skill_harness",
    ]


def test_cli_overrides_and_harness_filters():
    config = {
        "enabled_benchmarks": ["harness_bench"],
        "thinking_effort": "high",
        "harness_bench": {
            "task_ids": "all",
            "exclude_task_ids": [],
            "tags": [],
            "max_cases": None,
        },
    }
    args = Namespace(
        benchmarks=None,
        thinking_effort="xhigh",
        harness_task_ids="b,a",
        harness_tags=None,
        harness_max_cases=1,
    )
    resolved = apply_overrides(config, args)
    tasks = {
        "a": Namespace(tags={"file"}),
        "b": Namespace(tags={"file"}),
    }

    assert resolved["thinking_effort"] == "xhigh"
    assert select_harness_tasks(tasks, resolved["harness_bench"]) == ["b"]


def test_opencode_go_reports_mimo_highest_supported_effort():
    profile = {
        "provider": "opencode_go",
        "base_url": "https://opencode.ai/zen/go/v1",
        "model": "mimo-v2.5",
    }

    for effort in ("xhigh", "max"):
        thinking = resolve_thinking(profile, effort)
        assert thinking["requested"] == effort
        assert thinking["effective_reasoning_effort"] == "high"
        assert thinking["provider_options"]["reasoning_effort"] == "high"


def test_report_aggregates_harness_cases(tmp_path):
    store = RunStore(tmp_path)
    for case_id, score, errors in (("a", 1.0, 0), ("b", 0.5, 1)):
        store.save_case(
            "harness_bench",
            case_id,
            {
                "status": "completed",
                "case_id": case_id,
                "title": case_id,
                "score": score,
                "tags": ["file"],
                "tool_calls": 2,
                "tool_errors": errors,
            },
        )
    manifest = {
        "suite": "smoke",
        "profiles": {"target": {"id": "p", "model": "m"}},
        "thinking": {
            "target": {
                "requested": "high",
                "effective_reasoning_effort": "high",
            }
        },
        "source_commits": {"harness_bench": "a" * 40},
    }

    report = build_report(store, manifest)

    assert report["completed_cases"] == 2
    assert report["scores"]["outcome_score"] == 0.75
    assert report["scores"]["tool_error_rate"] == 0.25
    assert (tmp_path / "summary.md").is_file()


def test_skill_harness_has_ten_deterministic_tasks():
    source = ROOT / "benchmarks" / ".sources" / "harness-bench"
    sys.path.insert(0, str(source / "src"))
    from harnessbench.tasks import load_tasks

    tasks = load_tasks(ROOT / "benchmarks" / "skill_harness" / "tasks")

    assert len(tasks) == 10
    assert set(tasks) == {
        "skill-001-auto-script",
        "skill-002-reference-path",
        "skill-003-chinese-language",
        "skill-004-missing-resource",
        "skill-005-project-install",
        "skill-006-powershell-adaptation",
        "skill-007-activation-barrier",
        "skill-008-unchanged-read",
        "skill-009-exact-edit",
        "skill-010-skill-selection",
    }
    for task in tasks.values():
        assert (task.task_dir / task.prompt_file).is_file()
        assert (task.task_dir / task.oracle_module).is_file()
        assert (task.task_dir / task.fixtures_dir).is_dir()
    validation = validate_skill_harness(tasks)
    assert validation == {
        "tasks": 10,
        "skill_fixtures": 11,
        "bundled_scripts": 3,
        "oracles": "validated",
        "inputs": "validated",
    }


def test_report_aggregates_skill_harness_checks(tmp_path):
    store = RunStore(tmp_path)
    store.save_case(
        "skill_harness",
        "skill-a",
        {
            "status": "completed",
            "case_id": "skill-a",
            "title": "skill-a",
            "score": 1.0,
            "tags": ["skill"],
            "tool_calls": 2,
            "tool_errors": 0,
            "tool_outcomes": {"success": 1, "file_unchanged": 1},
            "oracle": {
                "checks": [
                    {"id": "active_skill", "pass": True},
                    {"id": "invoke_skill", "pass": True},
                    {"id": "activation_barrier", "pass": True},
                    {"id": "file_unchanged", "pass": True},
                    {"id": "exact_edit", "pass": True},
                    {"id": "skill_selection", "pass": True},
                ]
            },
        },
    )
    manifest = {
        "suite": "skill_harness",
        "profiles": {"target": {"id": "p", "model": "m"}},
        "thinking": {
            "target": {
                "requested": "high",
                "effective_reasoning_effort": "high",
            }
        },
        "source_commits": {"harness_bench": "a" * 40},
    }

    report = build_report(store, manifest)

    skill = report["scores"]["skill_harness"]
    assert skill["outcome_score"] == 1.0
    assert skill["activation_rate"] == 1.0
    assert skill["invoke_rate"] == 1.0
    assert skill["activation_barrier_rate"] == 1.0
    assert skill["file_unchanged_rate"] == 1.0
    assert skill["exact_edit_rate"] == 1.0
    assert skill["skill_selection_rate"] == 1.0
    assert skill["tool_outcomes"] == {"file_unchanged": 1, "success": 1}
    assert "Skill-Harness 回归" in (tmp_path / "summary.md").read_text("utf-8")
