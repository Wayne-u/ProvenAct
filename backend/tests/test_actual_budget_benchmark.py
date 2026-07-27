from __future__ import annotations

import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from acceptance.actual_budget_spec import (  # noqa: E402
    MAX_AGENTS_BYTES,
    SUITES,
    compose_agents,
    new_run_id,
    prompt_manifest,
    run_root,
    validate_run_id,
)
from acceptance.actual_budget_workspace import ActualBudgetWorkspace  # noqa: E402
from acceptance.actual_budget_runtime import benchmark_approval  # noqa: E402


def test_manifest_locks_all_three_design_skills():
    manifest = prompt_manifest()

    assert set(manifest) == {"main", "brand", "theme"}
    assert manifest["main"]["skill"] == "frontend-design"
    assert manifest["brand"]["skill"] == "brand-guidelines"
    assert manifest["theme"]["skill"] == "theme-factory"
    assert len(manifest["main"]["prompt_sha256"]) == 3


def test_agents_contract_stays_under_project_instruction_limit():
    upstream = "# Actual Budget\n\nExisting project rules."

    for suite in SUITES.values():
        combined = compose_agents(upstream, suite)
        assert len(combined.encode("utf-8")) < MAX_AGENTS_BYTES
        assert "Product delivery contract" in combined
        assert suite.scope in combined


def test_run_id_and_root_are_strictly_bounded(tmp_path):
    run_id = "actual-budget-20260727T120000Z-deadbeef"

    assert validate_run_id(run_id) == run_id
    assert run_root(run_id, str(tmp_path)) == (
        tmp_path.resolve()
        / "LocalRAG"
        / "benchmarks"
        / "actual-budget"
        / run_id
    )
    with pytest.raises(ValueError):
        validate_run_id("../actual-budget-20260727T120000Z-deadbeef")
    with pytest.raises(ValueError):
        validate_run_id("actual-budget-latest")


def test_new_run_id_requires_lowercase_hex_suffix():
    run_id = new_run_id("0123abcd")

    assert run_id.endswith("-0123abcd")
    with pytest.raises(ValueError):
        new_run_id("NOTHEX12")


def test_cleanup_rejects_paths_outside_benchmark_root(tmp_path):
    unsafe = ActualBudgetWorkspace(tmp_path / "not-a-benchmark" / "run")

    with pytest.raises(RuntimeError, match="拒绝删除"):
        unsafe.cleanup()


def test_benchmark_approval_only_allows_internal_opaque_execution():
    assert (
        benchmark_approval(
            {"risk_types": ["opaque_execution"], "targets": []}
        )
        == "once"
    )
    assert (
        benchmark_approval(
            {"risk_types": ["outside_workspace"], "targets": ["D:/other"]}
        )
        == "reject"
    )
    assert (
        benchmark_approval(
            {"risk_types": ["network_access"], "targets": ["github.com"]}
        )
        == "reject"
    )
