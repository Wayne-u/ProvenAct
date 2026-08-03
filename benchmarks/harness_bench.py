from __future__ import annotations

import importlib.util
import socket
import shutil
import subprocess
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .runtime import (
    AgentCaseSession,
    RunStore,
    reset_incomplete_workspace,
)
from .oracle_compat import prepare_oracle_module
PUBLIC_MOCK_TASKS = {"003-browser", "006-access-bilibili"}
LOCAL_HARNESS_TASKS = Path(__file__).parent / "provenact_harness" / "tasks"


def load_harness_tasks(source: Path) -> dict[str, Any]:
    from harnessbench.tasks import load_tasks

    upstream = load_tasks(source / "tasks")
    local = load_tasks(LOCAL_HARNESS_TASKS)
    duplicates = sorted(set(upstream).intersection(local))
    if duplicates:
        raise RuntimeError(f"ProvenAct Harness 任务 ID 冲突: {duplicates}")
    return {**upstream, **local}


def _load_module(path: Path, name: str) -> Any | None:
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wait_http(url: str, process, timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    error: Exception | None = None
    while time.monotonic() < deadline:
        if process and process.poll() is not None:
            raise RuntimeError(f"HTTP 服务提前退出: {url}")
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                response.read(1)
                if response.status < 500:
                    return
        except Exception as exc:
            error = exc
        time.sleep(0.2)
    raise RuntimeError(f"HTTP 服务未就绪: {url}: {error!r}")


def _prepare_public_mock(hooks, workspace: Path) -> dict[str, Any]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    local_page = f"http://127.0.0.1:{port}/"
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "http.server",
            str(port),
            "--bind",
            "127.0.0.1",
            "--directory",
            str(workspace / "www"),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    tunnel = None
    try:
        _wait_http(local_page, server)
        public_page, tunnel = hooks._start_public_tunnel(local_page.rstrip("/"))
    except Exception:
        server.terminate()
        if tunnel:
            tunnel.terminate()
        raise
    return {
        "MOCK_PAGE": public_page + "/",
        "server_pid": server.pid,
        "tunnel_pid": tunnel.pid if tunnel else 0,
    }


def _copy_fixtures(task, workspace: Path) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "in").mkdir()
    (workspace / "out").mkdir()
    fixtures = task.task_dir / task.fixtures_dir
    if not fixtures.is_dir():
        return
    for child in fixtures.iterdir():
        destination = workspace / child.name
        if child.is_dir():
            shutil.copytree(child, destination, dirs_exist_ok=True)
        else:
            shutil.copy2(child, destination)


def _prompt(task, prompt_name: str, workspace: Path, runtime_env: dict[str, str]) -> str:
    text = (task.task_dir / prompt_name).read_text(encoding="utf-8")
    text = text.replace("$WORKSPACE", str(workspace))
    for key, value in runtime_env.items():
        text = text.replace(f"${key}", value)
    return text


def _compact_events(events: list[dict]) -> list[dict]:
    compact: list[dict] = []
    for event in events:
        item = {
            "event_type": event.get("event_type"),
            "status": event.get("status"),
            "title": event.get("title"),
            "detail": event.get("detail"),
        }
        if tool := event.get("tool"):
            item["tool"] = {
                key: tool.get(key)
                for key in (
                    "tool_name",
                    "status",
                    "summary",
                    "elapsed_ms",
                    "error",
                    "error_code",
                    "parameters",
                    "results",
                )
            }
        compact.append(item)
    return compact


def _count_tool_errors(tool_events: list[dict]) -> int:
    return sum(
        1
        for tool in tool_events
        if tool.get("status") in {"error", "failed"} or tool.get("error_code")
    )


def _tool_outcomes(tool_events: list[dict]) -> dict[str, int]:
    outcomes: Counter[str] = Counter()
    for tool in tool_events:
        status = str(tool.get("status") or "")
        code = str(tool.get("error_code") or "")
        if status == "deferred" or code == "SKILL_CONTEXT_BARRIER":
            outcomes["deferred"] += 1
            continue
        if status in {"error", "failed"} or code:
            outcomes["policy_denied" if code == "POLICY_DENIED" else "tool_failure"] += 1
            continue
        fields = {
            str(item.get("label") or ""): str(item.get("value") or "")
            for item in tool.get("results") or []
        }
        if (
            tool.get("tool_name") == "read_file"
            and (
                fields.get("状态") == "未变化"
                or "未变化" in str(tool.get("summary") or "")
            )
        ):
            outcomes["file_unchanged"] += 1
        elif tool.get("tool_name") == "shell" and fields.get("退出码") not in {None, "0"}:
            outcomes["command_nonzero"] += 1
        else:
            outcomes["success"] += 1
    return dict(sorted(outcomes.items()))


def _require_succeeded(run: dict) -> None:
    if run.get("status") == "succeeded":
        return
    detail = run.get("error") or run.get("stage") or "无错误详情"
    raise RuntimeError(
        f"Agent run {run.get('id', 'unknown')} {run.get('status', 'unknown')}: {detail}"
    )


def _case_result(
    task,
    benchmark: str,
    workspace: Path,
    started_at: float,
    rounds: list[dict],
    messages: list[dict],
    oracle: dict,
    *,
    execution_error: str | None = None,
    metric_rounds: list[dict] | None = None,
) -> dict:
    measured = metric_rounds or rounds
    tool_events = [
        event["tool"]
        for round_data in measured
        for event in round_data["events"]
        if event.get("event_type") == "tool_finished" and event.get("tool")
    ]
    result = {
        "status": "completed",
        "benchmark": benchmark,
        "case_id": task.task_id,
        "title": task.title,
        "tags": task.tags,
        "score": float(oracle.get("outcome_score", 0.0)),
        "oracle": oracle,
        "run_status": measured[-1]["run"]["status"] if measured else "not_started",
        "tool_calls": len(tool_events),
        "tool_errors": _count_tool_errors(tool_events),
        "tool_outcomes": _tool_outcomes(tool_events),
        "rounds": measured,
        "metric_run_ids": [
            item["run"]["id"] for item in measured if item["run"].get("id")
        ],
        "messages": messages,
        "workspace": str(workspace),
        "elapsed_seconds": round(time.perf_counter() - started_at, 3),
    }
    if execution_error:
        result["execution_error"] = execution_error
    return result


def _scenario_rounds(api, rounds: list[dict], run_ids: list[str]) -> list[dict]:
    measured = list(rounds)
    known = {item["run"]["id"] for item in measured}
    for run_id in run_ids:
        if run_id in known:
            continue
        measured.append(
            {
                "run": api.json("GET", f"/runs/{run_id}"),
                "events": _compact_events(
                    api.json("GET", f"/runs/{run_id}/events")
                ),
            }
        )
        known.add(run_id)
    return measured


def _score_oracle(
    oracle_module,
    workspace: Path,
    *,
    rounds: list[dict] | None = None,
    messages: list[dict] | None = None,
) -> dict:
    try:
        if callable(getattr(oracle_module, "score_case", None)):
            return dict(
                oracle_module.score_case(
                    workspace,
                    rounds or [],
                    messages or [],
                )
            )
        return dict(oracle_module.score_workspace(workspace))
    except Exception as exc:
        return {
            "checks": [],
            "outcome_score": 0.0,
            "error": f"{type(exc).__name__}: {exc}",
        }


def _run_one(
    api,
    task,
    profile_id: str,
    run_root: Path,
    thinking_effort: str,
    *,
    benchmark: str = "harness_bench",
) -> dict:
    started_at = time.perf_counter()
    workspace_root = run_root / "workspaces" / benchmark
    workspace = workspace_root / task.task_id
    reset_incomplete_workspace(workspace, workspace_root)
    _copy_fixtures(task, workspace)
    hooks = _load_module(
        task.task_dir / task.hooks_module,
        f"harness_hooks_{task.task_id.replace('-', '_')}",
    )
    state: dict[str, Any] = {}
    runtime_env: dict[str, str] = {}
    if benchmark == "harness_bench" and task.task_id in PUBLIC_MOCK_TASKS:
        prepared = _prepare_public_mock(hooks, workspace)
        state.update(prepared)
        runtime_env.update(
            {key: value for key, value in prepared.items() if isinstance(value, str)}
        )
    elif hooks and callable(getattr(hooks, "prepare_runtime", None)):
        prepared = hooks.prepare_runtime(
            {"task": task, "sandbox": workspace.parent, "workspace": workspace}
        )
        if isinstance(prepared, dict):
            state.update(prepared)
            runtime_env.update(
                {key: value for key, value in prepared.items() if isinstance(value, str)}
            )

    session = AgentCaseSession.create(
        api,
        workspace,
        profile_id,
        f"{benchmark} {task.task_id}",
        task.title,
        thinking_effort,
    )
    rounds: list[dict] = []
    prompt_names = list(task.prompt_files or []) or [task.prompt_file]
    try:
        for round_index, prompt_name in enumerate(prompt_names):
            prompt = _prompt(task, prompt_name, workspace, runtime_env)
            started_hook = getattr(hooks, "on_run_started", None) if hooks else None

            def on_started(run: dict) -> None:
                if callable(started_hook):
                    started_hook(
                        {
                            "api": api,
                            "task": task,
                            "workspace": workspace,
                            "session_id": session.conversation_id,
                            "round_index": round_index,
                        },
                        state,
                        run,
                    )

            run, events = session.run(
                prompt,
                timeout=task.timeout_sec,
                thinking_effort=thinking_effort,
                on_started=on_started if callable(started_hook) else None,
            )
            rounds.append({"run": run, "events": _compact_events(events)})
            try:
                _require_succeeded(run)
            except RuntimeError as exc:
                error = str(exc)
                return _case_result(
                    task,
                    benchmark,
                    workspace,
                    started_at,
                    rounds,
                    session.messages(),
                    {"checks": [], "outcome_score": 0.0, "error": error},
                    execution_error=error,
                )
            if hooks and callable(getattr(hooks, "after_round", None)):
                updated = hooks.after_round(
                    {
                        "task": task,
                        "sandbox": workspace.parent,
                        "workspace": workspace,
                        "api": api,
                        "session_id": session.conversation_id,
                        "round_index": round_index,
                        "prompt_name": prompt_name,
                    },
                    state,
                    SimpleNamespace(
                        ok=run["status"] == "succeeded",
                        metadata={"run_id": run["id"], "status": run["status"]},
                        stdout="",
                        stderr="",
                    ),
                )
                if isinstance(updated, dict):
                    state.update(updated)
                    runtime_env.update(
                        {
                            key: value
                            for key, value in updated.items()
                            if isinstance(value, str)
                        }
                    )
        oracle_module = _load_module(
            task.task_dir / task.oracle_module,
            f"harness_oracle_{task.task_id.replace('-', '_')}",
        )
        has_oracle = oracle_module is not None and (
            callable(getattr(oracle_module, "score_case", None))
            or callable(getattr(oracle_module, "score_workspace", None))
        )
        if not has_oracle:
            raise RuntimeError(f"无有效 oracle: {task.oracle_module}")
        prepare_oracle_module(oracle_module, task)
        messages = session.messages()
        oracle = _score_oracle(
            oracle_module,
            workspace,
            rounds=rounds,
            messages=messages,
        )
        return _case_result(
            task,
            benchmark,
            workspace,
            started_at,
            rounds,
            messages,
            oracle,
            metric_rounds=_scenario_rounds(
                api,
                rounds,
                list(state.get("scenario_run_ids") or []),
            ),
        )
    finally:
        if hooks and callable(getattr(hooks, "cleanup_runtime", None)):
            hooks.cleanup_runtime(
                {"task": task, "sandbox": workspace.parent, "workspace": workspace},
                state,
            )


def _run_tasks(
    api,
    store: RunStore,
    profile_id: str,
    task_ids: list[str],
    thinking_effort: str,
    *,
    benchmark: str,
    tasks: dict[str, Any],
) -> list[dict]:
    results: list[dict] = []
    for index, task_id in enumerate(task_ids, start=1):
        previous = store.completed(benchmark, task_id)
        if previous:
            results.append(previous)
            continue
        print(f"[{benchmark} {index}/{len(task_ids)}] {task_id}", flush=True)
        result = _run_one(
            api,
            tasks[task_id],
            profile_id,
            store.root,
            thinking_effort,
            benchmark=benchmark,
        )
        store.save_case(benchmark, task_id, result)
        results.append(result)
    return results


def run_harness_bench(
    api,
    sources: dict[str, str],
    store: RunStore,
    profile_id: str,
    task_ids: list[str],
    thinking_effort: str,
) -> list[dict]:
    source = Path(sources["harness_bench"])
    sys.path.insert(0, str(source / "src"))
    return _run_tasks(
        api,
        store,
        profile_id,
        task_ids,
        thinking_effort,
        benchmark="harness_bench",
        tasks=load_harness_tasks(source),
    )


def run_skill_harness(
    api,
    store: RunStore,
    profile_id: str,
    task_ids: list[str],
    thinking_effort: str,
) -> list[dict]:
    from harnessbench.tasks import load_tasks

    return _run_tasks(
        api,
        store,
        profile_id,
        task_ids,
        thinking_effort,
        benchmark="skill_harness",
        tasks=load_tasks(Path(__file__).parent / "skill_harness" / "tasks"),
    )
