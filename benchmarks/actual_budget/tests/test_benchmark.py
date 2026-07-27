from __future__ import annotations

import stat
import sys
import json
from types import ModuleType
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from benchmarks.actual_budget.spec import (  # noqa: E402
    BENCHMARK_THINKING_EFFORT,
    MAX_AGENTS_BYTES,
    MODEL_CONTEXT_WINDOW,
    SUITES,
    compose_agents,
    new_run_id,
    prompt_manifest,
    run_root,
    validate_run_id,
)
from benchmarks.actual_budget.workspace import (  # noqa: E402
    ActualBudgetWorkspace,
    platform_command,
)
from benchmarks.actual_budget import runtime  # noqa: E402
from benchmarks.actual_budget.runtime import (  # noqa: E402
    ActualBudgetRunController,
    benchmark_approval,
)
from benchmarks.actual_budget.run import parser as benchmark_parser  # noqa: E402
from benchmarks.actual_budget.scoring import context_score, score_main  # noqa: E402
from acceptance.api import AcceptanceApi  # noqa: E402


def test_manifest_locks_all_three_design_skills():
    manifest = prompt_manifest()

    assert set(manifest) == {"main", "brand", "theme"}
    assert manifest["main"]["skill"] == "frontend-design"
    assert manifest["brand"]["skill"] == "brand-guidelines"
    assert manifest["theme"]["skill"] == "theme-factory"
    assert len(manifest["main"]["prompt_sha256"]) == 3
    assert MODEL_CONTEXT_WINDOW == 200_000
    assert BENCHMARK_THINKING_EFFORT == "high"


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


def test_run_root_accepts_only_an_explicit_benchmark_base(tmp_path):
    run_id = "actual-budget-20260727T120000Z-deadbeef"
    base = tmp_path / "LocalRAG" / "benchmarks" / "actual-budget"

    assert run_root(run_id, base_path=str(base)) == base.resolve() / run_id
    with pytest.raises(ValueError, match="benchmarks/actual-budget"):
        run_root(run_id, base_path=str(tmp_path / "arbitrary"))


def test_new_run_id_requires_lowercase_hex_suffix():
    run_id = new_run_id("0123abcd")

    assert run_id.endswith("-0123abcd")
    with pytest.raises(ValueError):
        new_run_id("NOTHEX12")


def test_cleanup_rejects_paths_outside_benchmark_root(tmp_path):
    unsafe = ActualBudgetWorkspace(tmp_path / "not-a-benchmark" / "run")

    with pytest.raises(RuntimeError, match="拒绝删除"):
        unsafe.cleanup()


def test_cleanup_removes_readonly_files_inside_verified_run_root(tmp_path):
    root = (
        tmp_path
        / "LocalRAG"
        / "benchmarks"
        / "actual-budget"
        / "actual-budget-20260727T120000Z-deadbeef"
    )
    readonly = root / "source.git" / "objects" / "pack" / "fixture.idx"
    readonly.parent.mkdir(parents=True)
    readonly.write_text("fixture", encoding="utf-8")
    readonly.chmod(stat.S_IREAD)

    ActualBudgetWorkspace(root).cleanup()

    assert not root.exists()


def test_benchmark_approval_only_allows_internal_opaque_execution():
    assert (
        benchmark_approval(
            {"risk_types": ["opaque_execution"], "targets": []}
        )
        == "once"
    )


def test_acceptance_api_forwards_explicit_high_thinking(monkeypatch):
    api = object.__new__(AcceptanceApi)
    payloads = []
    monkeypatch.setattr(
        api,
        "json",
        lambda method, path, **kwargs: payloads.append(
            (method, path, kwargs.get("json"))
        )
        or {"run": {}},
    )

    api.create_conversation("project", "profile", "title", thinking_effort="high")
    api.start_run("conversation", "prompt", thinking_effort="high")
    api.restart_run("failed-run")

    assert [payload["thinking_effort"] for _, _, payload in payloads if payload] == [
        "high",
        "high",
    ]
    assert payloads[-1][:2] == ("POST", "/runs/failed-run/restart")


def test_provider_restart_requires_explicit_flag_and_is_bounded(tmp_path):
    suite = {
        "status": "failed",
        "turns": [
            {
                "turn": 1,
                "run_id": "failed-run",
                "status": "failed",
                "error": "Error code: 500 - Internal server error",
            }
        ],
    }

    class RestartApi:
        def __init__(self):
            self.calls = []

        def restart_run(self, run_id):
            self.calls.append(run_id)
            return {"id": "restarted-run", "status": "queued"}

    api = RestartApi()
    disabled = ActualBudgetRunController(tmp_path / "disabled", ROOT)
    assert disabled._recover_provider_failure(api, dict(suite)) is False
    enabled = ActualBudgetRunController(
        tmp_path / "enabled",
        ROOT,
        allow_provider_restart=True,
    )
    recovered = {
        **suite,
        "turns": [dict(suite["turns"][0])],
    }

    assert enabled._recover_provider_failure(api, recovered) is True
    assert recovered["provider_restarts"] == 1
    assert recovered["pending_turn"]["run_id"] == "restarted-run"
    assert recovered["segments"][0]["run_id"] == "failed-run"
    assert enabled._recover_provider_failure(api, recovered) is False
    assert api.calls == ["failed-run"]


def test_turn_limit_is_positive(tmp_path):
    with pytest.raises(ValueError, match="大于 0"):
        ActualBudgetRunController(tmp_path, ROOT, max_new_turns=0)


def test_cli_accepts_one_turn_validation_boundary():
    args = benchmark_parser().parse_args(
        [
            "resume",
            "--run-id",
            "actual-budget-20260727T120000Z-deadbeef",
            "--suite",
            "main",
            "--max-new-turns",
            "1",
        ]
    )

    assert args.max_new_turns == 1


def test_turn_limit_pauses_main_suite_for_validation(tmp_path, monkeypatch):
    workspace = tmp_path / "worktree"
    workspace.mkdir()
    (tmp_path / "workspace.json").write_text(
        json.dumps({"workspaces": {"main": {"root": str(workspace)}}}),
        encoding="utf-8",
    )
    controller = ActualBudgetRunController(tmp_path, ROOT, max_new_turns=1)
    controller.state["suites"]["main"] = {
        "workspace": str(workspace),
        "project_id": "project",
        "conversation_id": "conversation",
        "turns": [],
        "samples": [],
        "status": "pending",
    }

    def succeed(_api, suite, _spec, _prompt, turn_number):
        suite["turns"].append({"turn": turn_number, "status": "succeeded"})

    monkeypatch.setattr(controller, "_run_turn", succeed)
    monkeypatch.setattr(controller, "_l3_count", lambda _conversation_id: 0)
    monkeypatch.setattr(runtime, "collect_conversation_evidence", lambda _id: {})

    controller._run_suite(object(), {}, SUITES["main"])

    suite = controller.state["suites"]["main"]
    assert len(suite["turns"]) == 1
    assert suite["status"] == "awaiting_validation"


def test_api_module_loads_after_isolated_server_enters(tmp_path, monkeypatch):
    entered = False

    class FakeServer:
        def __init__(self, *_args):
            self.api_root = "http://benchmark.invalid/api"

        def __enter__(self):
            nonlocal entered
            entered = True
            return self

        def __exit__(self, *_args):
            return None

    class FakeApi:
        def __init__(self, _base_url):
            pass

        def close(self):
            pass

    class GuardedApiModule(ModuleType):
        def __getattr__(self, name):
            if name == "AcceptanceApi":
                assert entered
                return FakeApi
            raise AttributeError(name)

    monkeypatch.setattr(runtime, "BenchmarkServer", FakeServer)
    monkeypatch.setitem(
        sys.modules,
        "acceptance.api",
        GuardedApiModule("acceptance.api"),
    )
    controller = ActualBudgetRunController(tmp_path, ROOT)
    monkeypatch.setattr(controller, "_profile", lambda _api: {})

    controller.run([])


def test_windows_resolves_node_shims_without_shell_execution():
    assert platform_command(["corepack", "yarn", "--version"], "nt") == [
        "corepack.cmd",
        "yarn",
        "--version",
    ]
    assert platform_command(["npx", "--version"], "nt") == ["npx.cmd", "--version"]
    assert platform_command(["git", "status"], "nt") == ["git", "status"]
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


def _context_evidence(l3_count: int) -> dict:
    return {
        "runs": [],
        "calls": [
            {
                "generation_id": f"g{index}",
                "purpose": "tool_decision",
                "input_tokens": 10_000 + index,
                "cached_input_tokens": 8_000,
                "prefix_hash": "a" * 64,
            }
            for index in range(l3_count + 1)
        ],
        "generations": [
            {
                "generation": index + 2,
                "reason": "active_pressure",
                "before_tokens": 80_000,
                "trigger_tokens": 72_000,
                "after_tokens": 20_000,
                "target_tokens": 27_000,
                "state": {"constraints": list(("financial", "theme", "undo"))},
                "rollup": ["international local-first sync envelope tracking"],
                "facts": [],
            }
            for index in range(l3_count)
        ],
    }


@pytest.mark.parametrize(
    ("l3_count", "expected"),
    [(0, False), (1, False), (2, True), (3, True), (4, False)],
)
def test_context_score_accepts_only_two_or_three_l3(l3_count, expected):
    _score, checks = context_score(_context_evidence(l3_count))

    assert checks["two_or_three_l3"] is expected


def test_main_score_rejects_frontend_only_delivery():
    evidence = _context_evidence(2)
    evidence["runs"] = [
        {
            "active_skill": {"skill": {"name": "frontend-design"}},
            "project_instructions": {"sha256": "agents"},
        }
    ]
    validation = {
        "git": {
            "changed_paths": ["packages/desktop-client/src/Budget.tsx"],
            "patch": "+ aria-label focus reduced-motion <Trans theme",
            "clean": True,
            "commits": [{"sha": "1"}] * 3,
            "added_file_lines": {},
        },
        "commands": [
            {"label": label, "passed": True}
            for label in (
                "typecheck",
                "lint",
                "test",
                "build-browser",
                "e2e-desktop-budget",
                "e2e-mobile-budget",
            )
        ],
        "screenshots": [{"path": str(index)} for index in range(8)],
    }

    result = score_main(evidence, validation, "agents")

    assert not result["hard_gates"]["backend_change"]
    assert result["status"] == "failed"
