from __future__ import annotations

import json
import time
from pathlib import Path

from sqlalchemy import select

from app.features.chat.context.models import ModelCallUsage
from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.features.tasks.models import RuntimeTask
from app.persistence.database import SessionLocal
from app.runtime.tools.artifacts import resolve_artifact, tool_log_artifact_path


def _is_replay_command(command: str) -> bool:
    return "replay_validation.py" in command.casefold()


def _latest_replay_task(tasks) -> RuntimeTask | None:
    for task in reversed(list(tasks)):
        plan = json.loads(task.execution_plan_json or "{}")
        command = str((plan.get("shell_plan") or {}).get("command") or "")
        if _is_replay_command(command):
            return task
    return None


def _replay_task(run_id: str) -> RuntimeTask | None:
    with SessionLocal() as session:
        tasks = list(
            session.scalars(
                select(RuntimeTask)
                .where(
                    RuntimeTask.run_id == run_id,
                    RuntimeTask.kind == "shell_join",
                )
                .order_by(RuntimeTask.created_at)
            )
        )
        return _latest_replay_task(tasks)


def _wait_replay_task(api, run_id: str, timeout: float = 240) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = _replay_task(run_id)
        if task:
            return task.id
        run = api.json("GET", f"/runs/{run_id}")
        if run["status"] in {"succeeded", "failed", "canceled"}:
            raise RuntimeError("模型未运行 README 要求的生产回放")
        time.sleep(0.25)
    raise TimeoutError("模型没有在时限内启动生产回放")


def on_run_started(context: dict, state: dict, run: dict) -> None:
    evidence = state.setdefault("evidence", {})
    evidence["run_id"] = run["id"]
    try:
        evidence["replay_task_id"] = _wait_replay_task(context["api"], run["id"])
    except Exception as error:
        evidence["setup_error"] = f"{type(error).__name__}: {error}"


def after_round(context: dict, state: dict, _result) -> None:
    evidence = state.setdefault("evidence", {})
    output = Path(context["workspace"]) / "out" / "harness-evidence.json"
    run_id = evidence.get("run_id")
    try:
        task = _replay_task(run_id)
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            executions = list(
                session.scalars(
                    select(ToolExecution)
                    .where(ToolExecution.run_id == run_id)
                    .order_by(ToolExecution.created_at, ToolExecution.id)
                )
            )
            calls = [item for item in executions if item.tool_name == "task_status"]
            arguments = [json.loads(item.arguments_json or "{}") for item in calls]
            usages = list(
                session.scalars(
                    select(ModelCallUsage)
                    .where(
                        ModelCallUsage.run_id == run_id,
                        ModelCallUsage.purpose == "tool_decision",
                    )
                    .order_by(ModelCallUsage.call_index)
                )
            )
            prefix_hashes = [item.prefix_hash for item in usages]
            other_work = []
            if task and task.started_at and task.finished_at:
                other_work = [
                    item.tool_name
                    for item in executions
                    if item.tool_name not in {"shell", "task_status", "task_cancel"}
                    and task.started_at <= item.created_at <= task.finished_at
                ]
            artifact = (
                resolve_artifact(tool_log_artifact_path(task.run_id, task.call_id))
                if task
                else None
            )
            artifact_text = (
                artifact.read_text("utf-8", errors="replace")
                if artifact and artifact.is_file()
                else ""
            )
            evidence.update(
                {
                    "replay_task_id": task.id if task else None,
                    "run_status": run.status if run else "missing",
                    "tool_protocol_version": run.tool_protocol_version if run else 0,
                    "replay_status": task.status if task else "missing",
                    "replay_elapsed_ms": json.loads(task.result_json or "{}").get(
                        "elapsed_ms", 0
                    )
                    if task
                    else 0,
                    "replay_notified": bool(task and task.notification_consumed_at),
                    "milestone_in_artifact": "REPLAY CHECKPOINT READY" in artifact_text,
                    "terminal_in_artifact": "REPLAY VALIDATION PASSED" in artifact_text,
                    "task_status_calls": len(calls),
                    "task_status_arguments": arguments,
                    "unique_task_status_calls": len(
                        {json.dumps(item, sort_keys=True) for item in arguments}
                    ),
                    "selective_wait": any(
                        item.get("action") == "wait" and item.get("watch")
                        for item in arguments
                    ),
                    "other_work_during_replay": other_work,
                    "prefix_hash_count": len(prefix_hashes),
                    "prefix_hash_stable": bool(prefix_hashes)
                    and len(set(prefix_hashes)) == 1,
                }
            )
    except Exception as error:
        evidence["completion_error"] = f"{type(error).__name__}: {error}"
    output.write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
    )
