from __future__ import annotations

import importlib.util
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .runtime import RunStore, wait_agent_run
from .selection import select_harness_tasks


def _load_module(path: Path, name: str) -> Any | None:
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _copy_fixtures(task, workspace: Path) -> None:
    workspace.mkdir(parents=True, exist_ok=False)
    (workspace / "in").mkdir()
    (workspace / "out").mkdir()
    fixtures = task.task_dir / task.fixtures_dir
    if not fixtures.is_dir():
        return
    for child in fixtures.iterdir():
        destination = workspace / child.name
        if child.is_dir():
            shutil.copytree(child, destination)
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


def _run_one(
    api,
    task,
    profile_id: str,
    run_root: Path,
    thinking_effort: str,
) -> dict:
    started_at = time.perf_counter()
    workspace = run_root / "workspaces" / "harness-bench" / task.task_id
    _copy_fixtures(task, workspace)
    hooks = _load_module(
        task.task_dir / task.hooks_module,
        f"harness_hooks_{task.task_id.replace('-', '_')}",
    )
    state: dict[str, Any] = {}
    runtime_env: dict[str, str] = {}
    if hooks and callable(getattr(hooks, "prepare_runtime", None)):
        prepared = hooks.prepare_runtime(
            {"task": task, "sandbox": workspace.parent, "workspace": workspace}
        )
        if isinstance(prepared, dict):
            state.update(prepared)
            runtime_env.update(
                {key: value for key, value in prepared.items() if isinstance(value, str)}
            )

    project = api.create_project(workspace, f"Harness-Bench {task.task_id}")
    conversation = api.create_conversation(
        project["id"],
        profile_id,
        task.title,
        thinking_effort=(
            "medium" if thinking_effort == "off" else thinking_effort
        ),
        permission_mode="auto",
        agent_mode="default",
    )
    rounds: list[dict] = []
    prompt_names = list(task.prompt_files or []) or [task.prompt_file]
    try:
        for round_index, prompt_name in enumerate(prompt_names):
            prompt = _prompt(task, prompt_name, workspace, runtime_env)
            started = api.start_run(
                conversation["id"],
                prompt,
                thinking_effort=thinking_effort,
                permission_mode="auto",
            )
            run, events = wait_agent_run(
                api, started["id"], timeout=task.timeout_sec
            )
            rounds.append({"run": run, "events": _compact_events(events)})
            if hooks and callable(getattr(hooks, "after_round", None)):
                updated = hooks.after_round(
                    {
                        "task": task,
                        "sandbox": workspace.parent,
                        "workspace": workspace,
                        "session_id": conversation["id"],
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
            if run["status"] != "succeeded":
                break

        oracle_module = _load_module(
            task.task_dir / task.oracle_module,
            f"harness_oracle_{task.task_id.replace('-', '_')}",
        )
        if oracle_module is None or not callable(
            getattr(oracle_module, "score_workspace", None)
        ):
            raise RuntimeError(f"无有效 oracle: {task.oracle_module}")
        oracle = dict(oracle_module.score_workspace(workspace))
        outcome = float(oracle.get("outcome_score", 0.0))
        tool_events = [
            event["tool"]
            for round_data in rounds
            for event in round_data["events"]
            if event.get("event_type") == "tool_finished" and event.get("tool")
        ]
        tool_errors = sum(
            1
            for tool in tool_events
            if tool.get("status") == "failed" or tool.get("error_code")
        )
        return {
            "status": "completed",
            "benchmark": "harness_bench",
            "case_id": task.task_id,
            "title": task.title,
            "tags": task.tags,
            "score": outcome,
            "oracle": oracle,
            "run_status": rounds[-1]["run"]["status"] if rounds else "not_started",
            "tool_calls": len(tool_events),
            "tool_errors": tool_errors,
            "rounds": rounds,
            "messages": api.json(
                "GET", f"/conversations/{conversation['id']}/messages"
            ),
            "workspace": str(workspace),
            "elapsed_seconds": round(time.perf_counter() - started_at, 3),
        }
    finally:
        if hooks and callable(getattr(hooks, "cleanup_runtime", None)):
            hooks.cleanup_runtime(
                {"task": task, "sandbox": workspace.parent, "workspace": workspace},
                state,
            )


def run_harness_bench(
    api,
    sources: dict[str, str],
    store: RunStore,
    profile_id: str,
    config: dict,
    thinking_effort: str,
) -> list[dict]:
    source = Path(sources["harness_bench"])
    sys.path.insert(0, str(source / "src"))
    from harnessbench.tasks import load_tasks

    tasks = load_tasks(source / "tasks")
    task_ids = select_harness_tasks(tasks, config)
    results: list[dict] = []
    for index, task_id in enumerate(task_ids, start=1):
        previous = store.completed("harness_bench", task_id)
        if previous:
            results.append(previous)
            continue
        print(f"[Harness-Bench {index}/{len(task_ids)}] {task_id}", flush=True)
        result = _run_one(
            api,
            tasks[task_id],
            profile_id,
            store.root,
            thinking_effort,
        )
        store.save_case("harness_bench", task_id, result)
        results.append(result)
    return results
