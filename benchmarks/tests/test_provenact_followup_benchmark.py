import json
from pathlib import Path
from types import SimpleNamespace

from benchmarks.cli import _task_fingerprint
from benchmarks.harness_bench import _load_module


TASK_ROOT = (
    Path(__file__).parents[1]
    / "provenact_harness"
    / "tasks"
    / "provenact-001-followup-steering"
)


def _evidence() -> dict:
    return {
        "slot_status": 409,
        "slot_code": "FOLLOWUP_SLOT_OCCUPIED",
        "steer_mode": "steer",
        "guidance_applied": True,
        "editing_status": "editing",
        "editing_paused_queue": True,
        "saved_attachment_count": 2,
        "new_attachment_name": "mapping-note.txt",
        "one_model_profile": True,
        "second_config": ["high", "ask"],
        "third_config": ["low", "full_access"],
        "run_ids": ["run-1", "run-2", "run-3"],
        "sequential_promotions": ["run-2", "run-3"],
        "run_statuses": ["succeeded", "succeeded", "succeeded"],
        "shell_task_succeeded": True,
        "shell_task_notified": True,
        "task_delivery_event": True,
        "worked_while_shell_running": True,
        "task_status_calls": 0,
        "prefix_hash_stable": True,
        "prefix_hash_count": 3,
    }


def _workspace(tmp_path: Path, evidence: dict) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "out" / "harness-evidence.json").write_text(
        json.dumps(evidence),
        encoding="utf-8",
    )
    (tmp_path / "out" / "release_report.md").write_text(
        "变更：完成可靠修复。\n验证：全部测试通过。\n风险：上游格式变化。\n" * 10,
        encoding="utf-8",
    )
    (tmp_path / "src" / "reconciliation.py").write_text(
        "from decimal import Decimal\n",
        encoding="utf-8",
    )


def test_runtime_reliability_oracle_requires_delivery_and_nonblocking_work(
    tmp_path,
    monkeypatch,
):
    oracle = _load_module(TASK_ROOT / "oracle_grade.py", "provenact_oracle_test")
    monkeypatch.setattr(
        oracle,
        "_hidden_checks",
        lambda _workspace: [{"name": "business", "passed": True}],
    )
    evidence = _evidence()
    _workspace(tmp_path, evidence)

    passing = oracle.score_case(tmp_path, [], [])
    assert passing["outcome_score"] == 1.0

    evidence["worked_while_shell_running"] = False
    evidence["task_status_calls"] = 3
    (tmp_path / "out" / "harness-evidence.json").write_text(
        json.dumps(evidence),
        encoding="utf-8",
    )
    failing = oracle.score_case(tmp_path, [], [])
    check = next(item for item in failing["checks"] if item["name"] == "nonblocking_work")
    assert check["passed"] is False
    assert failing["outcome_score"] < passing["outcome_score"]


def test_hook_waits_for_the_long_integration_shell():
    hooks = _load_module(TASK_ROOT / "hooks.py", "provenact_hooks_test")

    class Api:
        event_reads = 0

        def json(self, _method, path):
            if path.endswith("/events"):
                self.event_reads += 1
                command = (
                    "python -m pytest tests/test_reconciliation.py -q"
                    if self.event_reads == 1
                    else "python -m pytest tests/test_partner_integration.py -q"
                )
                return [{
                    "event_type": "tool_started",
                    "tool": {
                        "tool_name": "shell",
                        "parameters": [{"label": "命令", "value": command}],
                    },
                }]
            return {"status": "running"}

    api = Api()
    hooks._wait_for_test_shell(api, "run-1", timeout=1)
    assert api.event_reads == 2
    fixture = (TASK_ROOT / "fixtures" / "tests" / "test_partner_integration.py").read_text(
        encoding="utf-8"
    )
    assert "time.sleep(35)" in fixture
    assert "integration-ready" not in fixture


def test_local_task_fingerprint_changes_with_case_content(tmp_path):
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("first", encoding="utf-8")
    task = SimpleNamespace(task_dir=tmp_path)
    first = _task_fingerprint(task)

    prompt.write_text("second", encoding="utf-8")

    assert _task_fingerprint(task) != first
