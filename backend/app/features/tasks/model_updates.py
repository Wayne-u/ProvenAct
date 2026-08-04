from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import select, update

from app.features.chat.runs.events import add_event
from app.features.chat.runs.models import ConversationRun
from app.persistence.database import SessionLocal
from app.persistence.models import utcnow
from app.runtime.tools.state import ToolLoopState

from .models import RuntimeTask
from .output import read_output_delta, task_output_path
from .registry import task_registry


_TERMINAL = {"succeeded", "failed", "canceled", "interrupted"}


@dataclass(frozen=True)
class TaskBoundaryBatch:
    messages: list[dict]
    task_ids: tuple[str, ...]
    observation_ids: tuple[str, ...]


def _command(task: RuntimeTask, result: dict) -> tuple[str, str]:
    plan = json.loads(task.execution_plan_json or "{}")
    shell = plan.get("shell_plan") if isinstance(plan, dict) else {}
    shell = shell if isinstance(shell, dict) else {}
    return (
        str(
            result.get("command")
            or shell.get("display_command")
            or shell.get("command")
            or ""
        ),
        str(result.get("cwd") or shell.get("cwd") or ""),
    )


async def task_boundary_inputs(
    run_id: str,
    state: ToolLoopState,
) -> TaskBoundaryBatch:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run:
            return TaskBoundaryBatch([], (), ())
        observations = tuple(
            item
            for item in task_registry.pending_observations(run_id)
            if item.id not in state.task_observation_ids
        )
        tasks = list(
            session.scalars(
                select(RuntimeTask)
                .join(ConversationRun, RuntimeTask.run_id == ConversationRun.id)
                .where(
                    ConversationRun.conversation_id == run.conversation_id,
                    RuntimeTask.status.in_(_TERMINAL),
                    RuntimeTask.notification_consumed_at.is_(None),
                )
                .order_by(RuntimeTask.finished_at, RuntimeTask.created_at, RuntimeTask.id)
            )
        )
        observed_tasks = (
            {
                task.id: task
                for task in session.scalars(
                    select(RuntimeTask).where(
                        RuntimeTask.id.in_(item.task_id for item in observations)
                    )
                )
            }
            if observations
            else {}
        )
    messages = []
    for task in tasks:
        previous = state.task_statuses.get(task.id)
        state.task_statuses[task.id] = task.status
        if previous in _TERMINAL:
            continue
        result = json.loads(task.result_json or "{}")
        command, cwd = _command(task, result)
        payload = {
            "task_id": task.id,
            "kind": task.kind,
            "status": task.status,
            "command": command,
            "cwd": cwd,
            "exit_code": result.get("exit_code"),
            "elapsed_ms": result.get("elapsed_ms"),
            "timed_out": bool(result.get("timed_out")),
            "stdout_tail": str(result.get("stdout_tail") or ""),
            "stderr_tail": str(result.get("stderr_tail") or ""),
            "artifact_path": str(result.get("artifact_path") or ""),
            "error": task.error or "",
        }
        messages.append(
            {
                "role": "user",
                "content": (
                    "以下是系统主动送达的 Shell 任务终态，不是新的用户请求。"
                    "请结合当前任务继续工作，不要再次轮询该任务。\n"
                    f"<runtime_task_event>{json.dumps(payload, ensure_ascii=False)}"
                    "</runtime_task_event>"
                ),
            }
        )
    delivered_observation_ids = []
    for observation in observations:
        task = observed_tasks.get(observation.task_id)
        if not task or task.status in _TERMINAL:
            delivered_observation_ids.append(observation.id)
            continue
        output = read_output_delta(
            task_output_path(task.run_id, task.call_id),
            cursor=observation.cursor,
            max_bytes=32 * 1024,
        )
        payload = {
            "task_id": task.id,
            "kind": task.kind,
            "status": task.status,
            "reason": observation.reason,
            "channel": observation.channel,
            "matched_term": observation.matched_term,
            "output_delta": output.content,
            "output_cursor": output.end,
            "omitted_bytes": output.omitted_bytes,
        }
        messages.append(
            {
                "role": "user",
                "content": (
                    "以下是系统按你选择的条件送达的 Shell 输出事件，不是新的用户请求。"
                    "请根据内容决定继续当前工作、检查一次状态或重新等待；不要机械轮询，"
                    "也不要仅为报告状态而回复用户。\n"
                    f"<runtime_task_observation>{json.dumps(payload, ensure_ascii=False)}"
                    "</runtime_task_observation>"
                ),
            }
        )
        state.task_observation_ids.append(observation.id)
        delivered_observation_ids.append(observation.id)
    return TaskBoundaryBatch(
        messages,
        tuple(task.id for task in tasks),
        tuple(delivered_observation_ids),
    )


async def acknowledge_task_notifications(
    run_id: str,
    task_ids: tuple[str, ...],
    observation_ids: tuple[str, ...] = (),
) -> None:
    if not task_ids and not observation_ids:
        return
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status != "running":
            return
        tasks = list(
            session.scalars(
                select(RuntimeTask)
                .join(ConversationRun, RuntimeTask.run_id == ConversationRun.id)
                .where(
                    RuntimeTask.id.in_(task_ids),
                    RuntimeTask.notification_consumed_at.is_(None),
                    ConversationRun.conversation_id == run.conversation_id,
                )
            )
        )
        for task in tasks:
            claimed = session.execute(
                update(RuntimeTask)
                .where(
                    RuntimeTask.id == task.id,
                    RuntimeTask.notification_consumed_at.is_(None),
                )
                .values(
                    notification_run_id=run.id,
                    notification_consumed_at=utcnow(),
                )
            )
            if claimed.rowcount:
                add_event(
                    session,
                    run.id,
                    "runtime_task_delivered",
                    "已接收后台任务结果",
                    detail=f"{task.id} · {task.status}",
                    fields=[{"label": "任务", "value": task.id}],
                )
        session.commit()
    task_registry.acknowledge_observations(observation_ids)
