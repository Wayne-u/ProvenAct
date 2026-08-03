from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.features.chat.runs.models import ConversationRun
from app.features.projects.models import Project
from app.persistence.database import get_session
from app.persistence.models import Conversation
from app.runtime.tools.artifacts import resolve_artifact, tool_log_artifact_path

from .models import RuntimeTask
from .registry import task_registry


router = APIRouter(tags=["runtime-tasks"])


class RuntimeTaskRead(BaseModel):
    id: str
    run_id: str
    call_id: str
    kind: str
    status: str
    command: str
    cwd: str
    effect: str
    pid: int | None = None
    shell_version: str = ""
    exit_code: int | None = None
    elapsed_ms: int | None = None
    timed_out: bool = False
    artifact_available: bool = False
    error: str = ""
    notification_run_id: str | None = None
    notification_consumed_at: datetime | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class RuntimeTaskOutputRead(BaseModel):
    content: str
    start: int
    end: int
    total_bytes: int
    has_more_before: bool
    status: str


def _conversation(session: Session, conversation_id: str) -> Conversation:
    conversation = session.scalar(
        select(Conversation)
        .join(Project, Project.id == Conversation.project_id)
        .where(
            Conversation.id == conversation_id,
            Conversation.archived_at.is_(None),
            Project.archived_at.is_(None),
        )
    )
    if not conversation:
        raise HTTPException(404, "对话不存在或已归档")
    return conversation


def _conversation_task(
    session: Session,
    conversation_id: str,
    task_id: str,
) -> RuntimeTask:
    _conversation(session, conversation_id)
    task = session.scalar(
        select(RuntimeTask)
        .join(ConversationRun, ConversationRun.id == RuntimeTask.run_id)
        .where(
            RuntimeTask.id == task_id,
            ConversationRun.conversation_id == conversation_id,
        )
    )
    if not task:
        raise HTTPException(404, "后台任务不存在")
    return task


def _execution_details(task: RuntimeTask) -> tuple[str, str, str, str]:
    payload = json.loads(task.execution_plan_json)
    shell_plan = payload.get("shell_plan")
    if not isinstance(shell_plan, dict):
        raise RuntimeError("后台任务缺少 Shell 执行计划")
    command = shell_plan.get("display_command") or shell_plan.get("command")
    cwd = shell_plan.get("cwd")
    shell_version = shell_plan.get("shell_version")
    effect = payload.get("effect")
    if not all(isinstance(value, str) and value for value in (command, cwd, shell_version, effect)):
        raise RuntimeError("后台任务 Shell 执行计划不完整")
    return command, cwd, shell_version, effect


def _output_path(task: RuntimeTask) -> Path:
    return resolve_artifact(tool_log_artifact_path(task.run_id, task.call_id))


def _task_read(task: RuntimeTask) -> RuntimeTaskRead:
    result = json.loads(task.result_json or "{}")
    command, cwd, shell_version, effect = _execution_details(task)
    return RuntimeTaskRead(
        id=task.id,
        run_id=task.run_id,
        call_id=task.call_id,
        kind=task.kind,
        status=task.status,
        command=command,
        cwd=cwd,
        effect=effect,
        pid=result.get("pid"),
        shell_version=shell_version,
        exit_code=result.get("exit_code"),
        elapsed_ms=result.get("elapsed_ms"),
        timed_out=bool(result.get("timed_out")),
        artifact_available=_output_path(task).is_file(),
        error=task.error or "",
        notification_run_id=task.notification_run_id,
        notification_consumed_at=task.notification_consumed_at,
        created_at=task.created_at,
        started_at=task.started_at,
        finished_at=task.finished_at,
    )


def _read_utf8_window(path: Path, before: int | None, max_bytes: int) -> tuple[str, int, int, int]:
    total = path.stat().st_size
    end = min(before if before is not None else total, total)
    start = max(0, end - max_bytes)
    with path.open("rb") as stream:
        stream.seek(start)
        data = stream.read(end - start)
    for skipped in range(min(4, len(data) + 1)):
        try:
            return data[skipped:].decode("utf-8"), start + skipped, end, total
        except UnicodeDecodeError as exc:
            if exc.start != 0:
                return data[skipped:].decode("utf-8", errors="replace"), start + skipped, end, total
    raise RuntimeError("后台任务输出不是有效的 UTF-8 文本")


@router.get("/conversations/{conversation_id}/tasks", response_model=list[RuntimeTaskRead])
def get_conversation_tasks(
    conversation_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    session: Session = Depends(get_session),
):
    _conversation(session, conversation_id)
    tasks = session.scalars(
        select(RuntimeTask)
        .join(ConversationRun, ConversationRun.id == RuntimeTask.run_id)
        .where(ConversationRun.conversation_id == conversation_id)
        .order_by(RuntimeTask.created_at.desc(), RuntimeTask.id.desc())
        .limit(limit)
    )
    return [_task_read(task) for task in tasks]


@router.post(
    "/conversations/{conversation_id}/tasks/{task_id}/stop",
    response_model=RuntimeTaskRead,
)
async def stop_conversation_task(
    conversation_id: str,
    task_id: str,
    session: Session = Depends(get_session),
):
    task = _conversation_task(session, conversation_id, task_id)
    if task.status not in {"queued", "running"}:
        raise HTTPException(409, "只有等待或运行中的后台任务可以停止")
    await task_registry.cancel(task.run_id, task.id)
    session.expire_all()
    return _task_read(_conversation_task(session, conversation_id, task_id))


@router.get(
    "/conversations/{conversation_id}/tasks/{task_id}/output",
    response_model=RuntimeTaskOutputRead,
)
def get_conversation_task_output(
    conversation_id: str,
    task_id: str,
    before: int | None = Query(default=None, ge=0),
    max_bytes: int = Query(default=64 * 1024, ge=1024, le=512 * 1024),
    session: Session = Depends(get_session),
):
    task = _conversation_task(session, conversation_id, task_id)
    path = _output_path(task)
    if not path.is_file():
        raise HTTPException(404, "后台任务尚无输出")
    content, start, end, total = _read_utf8_window(path, before, max_bytes)
    return RuntimeTaskOutputRead(
        content=content,
        start=start,
        end=end,
        total_bytes=total,
        has_more_before=start > 0,
        status=task.status,
    )
