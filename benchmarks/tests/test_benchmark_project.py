from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from benchmarks.octobench import _safe_relative, _select_cases
from benchmarks.report import build_report
from benchmarks.runtime import RunStore


ROOT = Path(__file__).resolve().parents[2]


def test_locked_sources_and_suites_are_explicit():
    lock = json.loads(
        (ROOT / "benchmarks" / "source-lock.json").read_text(encoding="utf-8")
    )
    assert set(lock) == {
        "harness_bench",
        "octobench_runner",
        "octobench_data",
        "bfcl",
        "crane",
    }
    assert all(
        len(spec["commit"]) == 40
        for name, spec in lock.items()
        if name != "crane"
    )
    config = json.loads(
        (ROOT / "benchmarks" / "config.json").read_text(encoding="utf-8")
    )
    assert config["formal"]["harness_bench"]["task_ids"] == "all"
    assert config["formal"]["bfcl"]["categories"] == [
        "multi_turn_base",
        "multi_turn_miss_param",
        "irrelevance",
        "format_sensitivity",
    ]


def test_octobench_selection_and_safe_oci_path(tmp_path):
    rows = [
        {"instance_id": "b", "category": "Skill"},
        {"instance_id": "a", "category": "Skill"},
        {"instance_id": "c", "category": "SP"},
    ]
    (tmp_path / "OctoBench.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows), encoding="utf-8"
    )
    (tmp_path / "conflicts.jsonl").write_text(
        json.dumps({"instance_id": "z", "category": "Conflict"}),
        encoding="utf-8",
    )
    selected = _select_cases(
        tmp_path,
        {
            "categories": ["Skill", "SP"],
            "include_conflicts": True,
            "max_cases_per_category": 1,
            "max_conflicts": 1,
        },
    )
    assert [item["instance_id"] for item in selected] == ["a", "c", "z"]
    assert _safe_relative(
        "./workspace/project/src/main.py", PurePosixPath("workspace/project")
    ) == Path("src/main.py")
    assert _safe_relative(
        "workspace/other/main.py", PurePosixPath("workspace/project")
    ) is None


def test_report_aggregates_completed_cases(tmp_path):
    store = RunStore(tmp_path / "run")
    store.save_case(
        "harness_bench",
        "one",
        {
            "status": "completed",
            "case_id": "one",
            "score": 0.5,
            "tool_calls": 2,
            "tool_errors": 1,
            "tags": ["file"],
        },
    )
    store.save_case(
        "octobench",
        "two",
        {
            "status": "completed",
            "case_id": "two",
            "score": 1,
            "binary_score": 1,
            "category": "Skill",
        },
    )
    store.save_case(
        "bfcl_v4",
        "three",
        {
            "status": "completed",
            "case_id": "three",
            "score": 0,
            "category": "irrelevance",
        },
    )
    report = build_report(
        store,
        {
            "suite": "smoke",
            "profiles": {
                "target": {"id": "target"},
                "judge": {"id": "judge"},
            },
            "source_commits": {},
        },
    )
    assert report["scores"]["harness_bench"]["outcome_score"] == 0.5
    assert report["scores"]["octobench"]["checklist_score"] == 1.0
    assert report["scores"]["bfcl_v4"]["accuracy"] == 0.0
