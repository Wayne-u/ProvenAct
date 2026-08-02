from __future__ import annotations

import json

from sqlalchemy import select

from app.persistence.database import SessionLocal
from app.runtime.tools.state import ToolLoopState

from .models import RuntimeTask


_TERMINAL = {"succeeded", "failed", "canceled", "interrupted"}


async def shell_task_boundary_inputs(
    run_id: str,
    state: ToolLoopState,
) -> list[dict]:
    with SessionLocal() as session:
        tasks = list(
            session.scalars(
                select(RuntimeTask)
                .where(
                    RuntimeTask.run_id == run_id,
                    RuntimeTask.kind == "shell_join",
                )
                .order_by(RuntimeTask.created_at, RuntimeTask.id)
            )
        )
    messages = []
    for task in tasks:
        previous = state.task_statuses.get(task.id)
        state.task_statuses[task.id] = task.status
        if task.status not in _TERMINAL or previous in _TERMINAL:
            continue
        result = json.loads(task.result_json or "{}")
        payload = {
            "task_id": task.id,
            "status": task.status,
            "exit_code": result.get("exit_code"),
            "timed_out": bool(result.get("timed_out")),
            "stdout_tail": str(result.get("stdout_tail") or ""),
            "stderr_tail": str(result.get("stderr_tail") or ""),
            "error": task.error or "",
        }
        messages.append(
            {
                "role": "user",
                "content": (
                    "以下是系统主动送达的 Shell 任务终态，不是新的用户请求。"
                    "请结合当前任务继续工作，不要再次轮询该任务。\n"
                    f"<runtime_task_event>{json.dumps(payload, ensure_ascii=False)}</runtime_task_event>"
                ),
            }
        )
    return messages
