from __future__ import annotations

import hashlib
import json
import stat
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from benchmarks.actual_budget.spec import (  # noqa: E402
    BENCHMARK_THINKING_EFFORT,
    FORBIDDEN_USER_PROMPT_TERMS,
    MAX_AGENTS_BYTES,
    MODEL_CONTEXT_WINDOW,
    PROVIDER_500_RETRY_LIMIT,
    SCHEMA_VERSION,
    SUITES,
    compose_agents,
    new_run_id,
    prompt_manifest,
    run_root,
    user_prompts,
    validate_user_prompts,
    validate_run_id,
)
from benchmarks.actual_budget.workspace import (  # noqa: E402
    ActualBudgetWorkspace,
    configure_dependency_environment,
    platform_command,
)
from benchmarks.actual_budget import runtime  # noqa: E402
from benchmarks.actual_budget.runtime import (  # noqa: E402
    ActualBudgetRunController,
    benchmark_approval,
)
from benchmarks.actual_budget.run import (  # noqa: E402
    _runtime_contract,
    parser as benchmark_parser,
)
from benchmarks.actual_budget.scoring import (  # noqa: E402
    context_score,
    runtime_checks,
    score_main,
)
from acceptance.api import AcceptanceApi  # noqa: E402


def test_manifest_locks_all_three_design_skills():
    manifest = prompt_manifest()

    assert set(manifest) == {"main", "brand", "theme"}
    assert manifest["main"]["skill"] == "frontend-design"
    assert manifest["brand"]["skill"] == "brand-guidelines"
    assert manifest["theme"]["skill"] == "theme-factory"
    assert all(item["plan_prompt_sha256"] for item in manifest.values())
    assert len(manifest["main"]["prompt_sha256"]) == 3
    assert SCHEMA_VERSION == 3
    assert MODEL_CONTEXT_WINDOW == 200_000
    assert BENCHMARK_THINKING_EFFORT == "high"


def test_runtime_contract_reads_and_enforces_new_runtime_settings():
    settings = SimpleNamespace(
        agent_tool_max_calls=1_024,
        agent_tool_max_rounds=1_024,
        agent_run_parallelism=4,
        agent_tool_parallelism=4,
        local_inference_parallelism=1,
        shell_process_parallelism=4,
        shell_detached_parallelism=3,
        shell_foreground_yield_seconds=25,
    )

    contract = _runtime_contract(settings)

    assert contract["run_parallelism"] == 4
    assert contract["shell_foreground_yield_seconds"] == 25
    settings.agent_run_parallelism = 3
    with pytest.raises(RuntimeError, match="run_parallelism=3"):
        _runtime_contract(settings)


def test_user_prompts_are_product_requests_without_internal_capability_names():
    validate_user_prompts()

    combined = "\n".join(user_prompts()).casefold()
    assert not {
        term for term in FORBIDDEN_USER_PROMPT_TERMS if term in combined
    }
    assert "actual budget" in combined
    assert "ocean depths" in combined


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


def test_dependency_caches_stay_below_explicit_benchmark_base(tmp_path):
    root = (
        tmp_path
        / "LocalRAG"
        / "benchmarks"
        / "actual-budget"
        / "actual-budget-20260727T120000Z-deadbeef"
    )
    environment = {}

    configured = configure_dependency_environment(root, environment)

    cache = root.parent / "_cache"
    assert configured == environment
    assert set(configured) == {
        "COREPACK_HOME",
        "YARN_GLOBAL_FOLDER",
        "npm_config_cache",
        "PLAYWRIGHT_BROWSERS_PATH",
        "TEMP",
        "TMP",
        "XDG_CACHE_HOME",
        "YARN_ENABLE_GLOBAL_CACHE",
        "YARN_NM_MODE",
    }
    path_values = {
        key: value
        for key, value in configured.items()
        if key not in {"YARN_ENABLE_GLOBAL_CACHE", "YARN_NM_MODE"}
    }
    assert all(Path(value).is_relative_to(cache) for value in path_values.values())
    assert all(Path(value).is_dir() for value in path_values.values())
    assert configured["YARN_ENABLE_GLOBAL_CACHE"] == "true"
    assert configured["YARN_NM_MODE"] == "hardlinks-global"
    with pytest.raises(RuntimeError, match="benchmark 根目录之外"):
        configure_dependency_environment(tmp_path / "unsafe", {})


def test_new_run_id_requires_lowercase_hex_suffix():
    run_id = new_run_id("0123abcd")

    assert run_id.endswith("-0123abcd")
    with pytest.raises(ValueError):
        new_run_id("NOTHEX12")


def test_cleanup_rejects_paths_outside_benchmark_root(tmp_path):
    unsafe = ActualBudgetWorkspace(tmp_path / "not-a-benchmark" / "run")

    with pytest.raises(RuntimeError, match="拒绝删除"):
        unsafe.cleanup()


def test_prepare_can_resume_only_an_unchanged_workspace(tmp_path):
    root = (
        tmp_path
        / "benchmarks"
        / "actual-budget"
        / "actual-budget-20260727T120000Z-deadbeef"
    )
    workspace = ActualBudgetWorkspace(root)
    roots = {}
    for key, spec in SUITES.items():
        suite_root = workspace.worktrees / spec.workspace_name
        suite_root.mkdir(parents=True)
        agents = f"{key} rules".encode()
        (suite_root / "AGENTS.md").write_bytes(agents)
        roots[key] = {
            "root": str(suite_root),
            "fixture_head": f"{key}-head",
            "agents_sha256": hashlib.sha256(agents).hexdigest(),
            "agents_bytes": len(agents),
        }
    workspace.source.mkdir(parents=True)
    workspace.state_path.write_text(
        json.dumps(
            {
                "repository": {
                    "url": "https://github.com/actualbudget/actual.git",
                    "tag": "v26.7.0",
                    "sha": "111ea5f71ce97105376bd1472f2e1f3fa22139ad",
                },
                "source": str(workspace.source),
                "workspaces": roots,
            }
        ),
        encoding="utf-8",
    )

    workspace._run = lambda _command, cwd: type(
        "Result",
        (),
        {
            "returncode": 0,
            "stdout": next(
                value["fixture_head"]
                for value in roots.values()
                if Path(value["root"]) == cwd
            ),
            "stderr": "",
        },
    )()

    assert workspace.validate_prepared()["workspaces"] == roots
    (Path(roots["main"]["root"]) / "AGENTS.md").write_text(
        "changed",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="AGENTS.md 快照已变化"):
        workspace.validate_prepared()


def test_local_yarn_archives_are_removed_without_touching_runtime(tmp_path):
    cache = tmp_path / ".yarn" / "cache"
    cache.mkdir(parents=True)
    archive = cache / "package.zip"
    temporary = cache / "package.zip-install.tmp"
    marker = cache / ".gitignore"
    runtime = tmp_path / ".yarn" / "releases" / "yarn.cjs"
    archive.write_bytes(b"archive")
    temporary.write_bytes(b"temporary")
    marker.write_text("marker", encoding="utf-8")
    runtime.parent.mkdir(parents=True)
    runtime.write_text("runtime", encoding="utf-8")

    ActualBudgetWorkspace._remove_local_yarn_archives(tmp_path)

    assert not archive.exists()
    assert not temporary.exists()
    assert marker.is_file()
    assert runtime.is_file()


def test_dependencies_install_lazily_per_suite(tmp_path):
    root = (
        tmp_path
        / "benchmarks"
        / "actual-budget"
        / "actual-budget-20260727T120000Z-deadbeef"
    )
    workspace = ActualBudgetWorkspace(root)
    workspaces = {}
    for key, spec in SUITES.items():
        suite_root = workspace.worktrees / spec.workspace_name
        suite_root.mkdir(parents=True)
        workspaces[key] = {"root": str(suite_root)}
    workspace.state_path.write_text(
        json.dumps({"workspaces": workspaces}),
        encoding="utf-8",
    )
    calls = []

    def runner(command, cwd):
        calls.append((command, cwd))
        if command[-1] == "--version":
            output = (
                "Version 1.50.0"
                if "playwright" in command
                else "4.13.0"
            )
        else:
            output = ""
        if command[-2:] == ["install", "--immutable"]:
            (cwd / "node_modules").mkdir()
        return subprocess.CompletedProcess(command, 0, output, "")

    workspace._run = runner

    brand = workspace.install_dependencies(("brand",))

    assert brand["suites"] == {"brand": True}
    assert not any("playwright" in command for command, _cwd in calls)
    calls.clear()

    main = workspace.install_dependencies(("main",))
    playwright = workspace.install_browser()

    assert main["suites"] == {"brand": True, "main": True}
    assert playwright == "Version 1.50.0"
    assert workspace.load()["dependencies"]["playwright"] == "Version 1.50.0"
    assert any(
        command[-2:] == ["install", "chromium"] for command, _cwd in calls
    )


def test_before_default_waits_after_plan(tmp_path, monkeypatch):
    workspace = tmp_path / "worktree"
    workspace.mkdir()
    (tmp_path / "workspace.json").write_text(
        json.dumps({"workspaces": {"main": {"root": str(workspace)}}}),
        encoding="utf-8",
    )
    boundaries = []
    controller = ActualBudgetRunController(
        tmp_path,
        ROOT,
        before_default=lambda spec: boundaries.append(f"browser:{spec.key}"),
    )
    controller.state["suites"]["main"] = {
        "workspace": str(workspace),
        "project_id": "project",
        "conversation_id": "conversation",
        "plan": None,
        "turns": [],
        "samples": [],
        "status": "pending",
    }

    def plan(_api, suite, _spec, _workspace):
        boundaries.append("plan")
        suite["plan"] = {"status": "succeeded"}

    monkeypatch.setattr(controller, "_run_plan", plan)
    monkeypatch.setattr(controller, "_l3_count", lambda _conversation_id: 0)
    monkeypatch.setattr(
        controller,
        "_run_turn",
        lambda _api, suite, *_args: suite["turns"].append(
            {"status": "succeeded"}
        ),
    )
    monkeypatch.setattr(runtime, "collect_conversation_evidence", lambda _id: {})

    class FakeApi:
        def json(self, method, path, **kwargs):
            assert (method, path, kwargs["json"]) == (
                "PATCH",
                "/conversations/conversation",
                {"agent_mode": "default"},
            )
            boundaries.append("default")
            return {}

    controller._run_suite(FakeApi(), {}, SUITES["main"])

    assert boundaries[:3] == ["plan", "browser:main", "default"]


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


def test_provider_500_restarts_current_operation_at_most_three_times(
    tmp_path,
    monkeypatch,
):
    controller = ActualBudgetRunController(tmp_path, ROOT)
    suite = {
        "pending_turn": {
            "turn": 1,
            "run_id": "run-0",
            "status": "queued",
            "provider_500_retries": 0,
        },
        "segments": [],
    }

    class RestartApi:
        def __init__(self):
            self.calls = []

        def restart_run(self, run_id):
            self.calls.append(run_id)
            return {"id": f"run-{len(self.calls)}", "status": "queued"}

    api = RestartApi()
    monkeypatch.setattr(
        controller,
        "_wait_run",
        lambda _api, _suite, _spec, accepted, *, label: {
            "run_id": accepted["id"],
            "status": "failed",
            "error": "Error code: 500 - Internal server error",
        },
    )

    result = controller._wait_with_provider_retries(
        api,
        suite,
        SUITES["main"],
        {"id": "run-0", "status": "queued"},
        label="turn=1",
        pending_key="pending_turn",
    )

    assert PROVIDER_500_RETRY_LIMIT == 3
    assert result["provider_500_retries"] == 3
    assert api.calls == ["run-0", "run-1", "run-2"]
    assert len(suite["segments"]) == 3
    assert all(
        item["recovery"] == "provider_500_restart"
        for item in suite["segments"]
    )


@pytest.mark.parametrize(
    "error",
    (
        "Error code: 500 - Internal server error",
        "HTTP 500 Internal Server Error",
        "status_code=500 upstream failure",
        "500 Internal Server Error",
    ),
)
def test_provider_500_recognizes_supported_opencode_go_errors(
    tmp_path,
    monkeypatch,
    error,
):
    controller = ActualBudgetRunController(tmp_path, ROOT)
    suite = {
        "pending_plan": {
            "run_id": "failed",
            "status": "queued",
            "provider_500_retries": 2,
        },
        "segments": [],
    }

    class RestartApi:
        def restart_run(self, _run_id):
            return {"id": "retry", "status": "queued"}

    responses = iter(
        (
            {"run_id": "failed", "status": "failed", "error": error},
            {"run_id": "retry", "status": "succeeded", "error": ""},
        )
    )
    monkeypatch.setattr(
        controller,
        "_wait_run",
        lambda *_args, **_kwargs: next(responses),
    )

    result = controller._wait_with_provider_retries(
        RestartApi(),
        suite,
        SUITES["main"],
        {"id": "failed", "status": "queued"},
        label="plan",
        pending_key="pending_plan",
    )

    assert result["status"] == "succeeded"
    assert result["provider_500_retries"] == 3


def test_non_500_provider_failure_is_not_retried(tmp_path, monkeypatch):
    controller = ActualBudgetRunController(tmp_path, ROOT)
    suite = {
        "pending_plan": {
            "run_id": "failed",
            "status": "queued",
            "provider_500_retries": 0,
        }
    }

    class RestartApi:
        def restart_run(self, _run_id):
            raise AssertionError("非 500 不应重启")

    monkeypatch.setattr(
        controller,
        "_wait_run",
        lambda *_args, **_kwargs: {
            "run_id": "failed",
            "status": "failed",
            "error": "Error code: 502 - Bad gateway",
        },
    )

    result = controller._wait_with_provider_retries(
        RestartApi(),
        suite,
        SUITES["main"],
        {"id": "failed", "status": "queued"},
        label="plan",
        pending_key="pending_plan",
    )

    assert result["provider_500_retries"] == 0


def test_plan_run_uses_mode_and_skill_metadata_outside_user_prompt(
    tmp_path,
    monkeypatch,
):
    controller = ActualBudgetRunController(tmp_path, ROOT)
    suite = {"conversation_id": "conversation", "samples": []}
    calls = []

    class FakeApi:
        def start_run(self, conversation_id, content, **kwargs):
            calls.append((conversation_id, content, kwargs))
            return {"id": "plan-run", "status": "queued"}

        def json(self, method, path, **_kwargs):
            assert (method, path) == (
                "GET",
                "/runs/plan-run/workspace-changes",
            )
            return {"changes": []}

    monkeypatch.setattr(
        controller,
        "_workspace_signature",
        lambda _workspace: {"head": "head", "status": ""},
    )
    monkeypatch.setattr(
        controller,
        "_wait_with_provider_retries",
        lambda *_args, **_kwargs: {
            "run_id": "plan-run",
            "status": "succeeded",
            "error": "",
        },
    )

    controller._run_plan(
        FakeApi(),
        suite,
        SUITES["main"],
        tmp_path,
    )

    _, content, arguments = calls[0]
    assert content == SUITES["main"].plan_prompt
    assert SUITES["main"].skill not in content.casefold()
    assert arguments["agent_mode"] == "plan"
    assert arguments["requested_skill"] == SUITES["main"].skill
    assert suite["plan"]["audited_change_count"] == 0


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
        "plan": {"status": "succeeded"},
        "turns": [],
        "samples": [],
        "status": "pending",
    }

    def succeed(_api, suite, _spec, _prompt, turn_number):
        suite["turns"].append({"turn": turn_number, "status": "succeeded"})

    monkeypatch.setattr(controller, "_run_turn", succeed)
    monkeypatch.setattr(controller, "_l3_count", lambda _conversation_id: 0)
    monkeypatch.setattr(runtime, "collect_conversation_evidence", lambda _id: {})

    class FakeApi:
        def json(self, method, path, **kwargs):
            assert (method, path, kwargs["json"]) == (
                "PATCH",
                "/conversations/conversation",
                {"agent_mode": "default"},
            )
            return {}

    controller._run_suite(FakeApi(), {}, SUITES["main"])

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


def test_runtime_checks_observe_plan_boundary_and_parallel_edits():
    plan_answer = (
        "# 目标\n交付目标。\n# 范围\n影响范围。\n# 顺序\n实施顺序。"
        "\n# 测试\n测试验收。\n# 未决问题\n无。\n"
    ) * 12
    evidence = {
        "runs": [
            {
                "id": "plan",
                "agent_mode": "plan",
                "prompt": "请调查预算工作区并制定计划。",
                "answer": plan_answer,
                "tool_protocol_version": 4,
                "tool_schema_hash": "schema",
            },
            {
                "id": "default",
                "agent_mode": "default",
                "prompt": "请依据计划完成预算工作区改造。",
                "answer": "完成。",
                "tool_protocol_version": 4,
                "tool_schema_hash": "schema",
            },
        ],
        "tools": [
            {
                "id": "edit-a",
                "name": "edit_file",
                "arguments": {"path": "a.ts"},
                "error_code": "",
                "shell_version": "",
            },
            {
                "id": "edit-b",
                "name": "edit_file",
                "arguments": {"path": "b.ts"},
                "error_code": "",
                "shell_version": "",
            },
        ],
        "events": [
            {
                "event_type": "tool_started",
                "tool_execution_id": "edit-a",
            },
            {
                "event_type": "tool_started",
                "tool_execution_id": "edit-b",
            },
            {
                "event_type": "tool_finished",
                "tool_execution_id": "edit-a",
            },
            {
                "event_type": "tool_finished",
                "tool_execution_id": "edit-b",
            },
        ],
        "patches": [],
        "tasks": [
            {
                "kind": "shell_join",
                "shell_version": "7.6.3",
            }
        ],
        "benchmark": {
            "plan": {
                "workspace_before": {"head": "base", "status": ""},
                "workspace_after": {"head": "base", "status": ""},
                "audited_change_count": 0,
            },
            "runtime_samples": [{"status": "waiting_task"}],
        },
    }

    checks, metrics = runtime_checks(evidence)

    assert all(checks.values())
    assert metrics == {
        "parallel_tool_peak": 2,
        "parallel_independent_edits": True,
        "provider_500_retries": 0,
        "shell_join_tasks": 1,
        "detached_services": 0,
        "waiting_task_observed": True,
        "shell_versions": ["7.6.3"],
        "protocol_failures": 0,
    }
