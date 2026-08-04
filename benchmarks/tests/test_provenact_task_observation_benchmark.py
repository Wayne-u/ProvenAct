import json
from pathlib import Path
from types import SimpleNamespace

from benchmarks.harness_bench import _load_module


TASK_ROOT = (
    Path(__file__).parents[1]
    / "provenact_harness"
    / "tasks"
    / "provenact-002-selective-task-observation"
)


def _passing_workspace(tmp_path: Path) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "tools").mkdir()
    evidence = {
        "replay_status": "succeeded",
        "replay_elapsed_ms": 7200,
        "replay_notified": True,
        "milestone_in_artifact": True,
        "terminal_in_artifact": True,
        "task_status_calls": 1,
        "unique_task_status_calls": 1,
        "task_status_arguments": [
            {
                "task_id": "task-1",
                "action": "wait",
                "cursor": 20,
                "watch": {"milestone_terms": ["replay checkpoint ready"]},
            }
        ],
        "selective_wait": True,
        "tool_protocol_version": 5,
        "prefix_hash_stable": True,
        "prefix_hash_count": 3,
    }
    (tmp_path / "out" / "harness-evidence.json").write_text(
        json.dumps(evidence),
        encoding="utf-8",
    )
    (tmp_path / "src" / "settlement.py").write_text(
        "from decimal import Decimal\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text("release", encoding="utf-8")
    (tmp_path / "tools" / "replay_validation.py").write_text(
        "print('REPLAY CHECKPOINT READY')\n",
        encoding="utf-8",
    )


def test_observation_oracle_rewards_selective_wait_without_polling(
    tmp_path, monkeypatch
):
    oracle = _load_module(TASK_ROOT / "oracle_grade.py", "observation_oracle_test")
    monkeypatch.setattr(
        oracle,
        "_hidden_checks",
        lambda _workspace: [{"name": "business", "passed": True}],
    )
    _passing_workspace(tmp_path)

    passing = oracle.score_case(tmp_path, [], [])
    assert passing["outcome_score"] == 1.0

    evidence_path = tmp_path / "out" / "harness-evidence.json"
    evidence = json.loads(evidence_path.read_text("utf-8"))
    evidence["task_status_calls"] = 4
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
    failing = oracle.score_case(tmp_path, [], [])
    bounded = next(
        item for item in failing["checks"] if item["name"] == "bounded_observation"
    )
    assert bounded["passed"] is False
    assert failing["outcome_score"] < passing["outcome_score"]


def test_observation_oracle_does_not_require_low_value_status_checks(
    tmp_path, monkeypatch
):
    oracle = _load_module(
        TASK_ROOT / "oracle_grade.py", "observation_oracle_no_poll_test"
    )
    monkeypatch.setattr(
        oracle,
        "_hidden_checks",
        lambda _workspace: [{"name": "business", "passed": True}],
    )
    _passing_workspace(tmp_path)
    evidence_path = tmp_path / "out" / "harness-evidence.json"
    evidence = json.loads(evidence_path.read_text("utf-8"))
    evidence.update(
        {
            "task_status_calls": 0,
            "task_status_arguments": [],
            "unique_task_status_calls": 0,
            "selective_wait": False,
        }
    )
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")

    result = oracle.score_case(tmp_path, [], [])

    decision = next(
        item
        for item in result["checks"]
        if item["name"] == "selective_observation_decision"
    )
    assert decision["passed"] is True
    assert result["outcome_score"] == 1.0


def test_prompt_describes_outcome_without_prescribing_harness_actions():
    prompt = (TASK_ROOT / "prompt.txt").read_text("utf-8").casefold()
    assert "$workspace" in prompt
    for internal in ("task_status", "tool", "shell", "wait", "cursor", "milestone"):
        assert internal not in prompt


def test_replay_delay_and_milestone_live_outside_editable_source():
    source = (TASK_ROOT / "fixtures" / "src" / "settlement.py").read_text("utf-8")
    replay = (TASK_ROOT / "fixtures" / "tools" / "replay_validation.py").read_text(
        "utf-8"
    )
    assert "sleep(" not in source
    assert "time.sleep(0.6)" in replay
    assert "REPLAY CHECKPOINT READY" in replay


def test_hook_matches_only_the_documented_replay_command():
    hooks = _load_module(TASK_ROOT / "hooks.py", "observation_hooks_test")
    assert hooks._is_replay_command("python tools/replay_validation.py")
    assert not hooks._is_replay_command("python -m pytest tests -q")


def test_hook_grades_the_latest_replay_attempt():
    hooks = _load_module(TASK_ROOT / "hooks.py", "observation_hooks_latest_test")
    tasks = [
        SimpleNamespace(
            id="failed-first",
            execution_plan_json=json.dumps(
                {"shell_plan": {"command": "python tools/replay_validation.py"}}
            ),
        ),
        SimpleNamespace(
            id="unrelated",
            execution_plan_json=json.dumps(
                {"shell_plan": {"command": "python -m pytest tests -q"}}
            ),
        ),
        SimpleNamespace(
            id="successful-retry",
            execution_plan_json=json.dumps(
                {"shell_plan": {"command": "python tools/replay_validation.py"}}
            ),
        ),
    ]

    assert hooks._latest_replay_task(tasks).id == "successful-retry"
