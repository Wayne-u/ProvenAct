from __future__ import annotations

import json

from sqlalchemy import select

from app.features.chat.context.models import ContextArtifact
from app.features.chat.runs.models import ConversationRun, RunEvent, ToolExecution
from app.features.tasks.models import RuntimeTask
from app.persistence.database import SessionLocal
from app.runtime.tools.artifacts import artifact_metadata


_TERMINAL = {"succeeded", "failed", "canceled", "interrupted"}


def _summary(task: RuntimeTask, result: dict) -> str:
    if task.error:
        return task.error
    if result.get("exit_code") is not None:
        return f"Shell 命令退出码 {result['exit_code']}"
    return "Shell 后台任务已完成"


def _is_tool_error(task: RuntimeTask, result: dict) -> bool:
    return bool(result.get("timed_out")) or task.status in {"canceled", "interrupted"} or (
        task.status == "failed" and result.get("exit_code") is None
    )


def sync_terminal_task_tool(task_id: str) -> None:
    with SessionLocal.begin() as session:
        task = session.get(RuntimeTask, task_id)
        if not task or task.status not in _TERMINAL:
            return
        execution = session.scalar(
            select(ToolExecution).where(
                ToolExecution.run_id == task.run_id,
                ToolExecution.call_id == task.call_id,
                ToolExecution.tool_name == "shell",
            )
        )
        if not execution:
            return
        run = session.get(ConversationRun, task.run_id)
        if not run:
            return

        result = json.loads(task.result_json or "{}")
        previous = json.loads(execution.result_json or "{}")
        artifact_key = str(result.get("artifact_path") or "")
        artifact_details = {}
        if artifact_key:
            sha256, byte_count, artifact_tokens = artifact_metadata(
                artifact_key,
                "text/plain; charset=utf-8",
            )
            artifact_details = {
                "artifact_media_type": "text/plain; charset=utf-8",
                "artifact_byte_count": byte_count,
            }
            if not session.scalar(
                select(ContextArtifact).where(ContextArtifact.storage_key == artifact_key)
            ):
                session.add(
                    ContextArtifact(
                        conversation_id=run.conversation_id,
                        run_id=run.id,
                        kind="tool_result",
                        storage_key=artifact_key,
                        sha256=sha256,
                        byte_count=byte_count,
                        token_count=artifact_tokens,
                        media_type="text/plain; charset=utf-8",
                    )
                )

        summary = _summary(task, result)
        tool_error = _is_tool_error(task, result)
        elapsed_ms = int(result.get("elapsed_ms") or 0)
        execution.status = "error" if tool_error else "completed"
        execution.error = summary if tool_error else None
        execution.elapsed_ms = elapsed_ms
        execution.finished_at = task.finished_at
        execution.result_json = json.dumps(
            {
                "display_name": previous.get("display_name") or "运行 Shell 命令",
                "summary": summary,
                "fields": [
                    {"label": "退出码", "value": str(result.get("exit_code", "—"))},
                    {"label": "耗时", "value": f"{elapsed_ms / 1000:.1f} 秒"},
                ],
                "is_error": tool_error,
                "artifact_path": artifact_key,
                **artifact_details,
                "data": {
                    **result,
                    "task_id": task.id,
                    "status": task.status,
                    "kind": task.kind,
                },
            },
            ensure_ascii=False,
        )
        latest_event = session.scalar(
            select(RunEvent)
            .where(RunEvent.tool_execution_id == execution.id)
            .order_by(RunEvent.id.desc())
        )
        if not latest_event or latest_event.event_type != "runtime_task_finished":
            session.add(
                RunEvent(
                    run_id=run.id,
                    event_type="runtime_task_finished",
                    title=previous.get("display_name") or "运行 Shell 命令",
                    detail=summary,
                    tool_execution_id=execution.id,
                    fields_json="[]",
                    citations_json="[]",
                    status="failed" if tool_error else "succeeded",
                )
            )


def sync_terminal_shell_call(run_id: str, call_id: str) -> None:
    with SessionLocal() as session:
        task_id = session.scalar(
            select(RuntimeTask.id).where(
                RuntimeTask.run_id == run_id,
                RuntimeTask.call_id == call_id,
                RuntimeTask.status.in_(_TERMINAL),
            )
        )
    if task_id:
        sync_terminal_task_tool(task_id)
