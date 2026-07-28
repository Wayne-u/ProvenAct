from __future__ import annotations

import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.features.chat.runs.models import ConversationRun
from app.features.projects.models import Project
from app.persistence.database import get_session
from app.persistence.models import Conversation
from app.runtime.tools.artifacts import resolve_artifact

from .models import RuntimeTask
from .registry import task_registry


router = APIRouter(tags=["runtime-tasks"])


class RuntimeTaskRead(BaseModel):
    id: str
    run_id: str
    conversation_id: str
    conversation_title: str
    call_id: str
    kind: str
    status: str
    pid: int | None = None
    shell_version: str = ""
    exit_code: int | None = None
    elapsed_ms: int | None = None
    timed_out: bool = False
    artifact_available: bool = False
    error: str = ""
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


def _task_read(
    task: RuntimeTask,
    conversation_id: str,
    conversation_title: str,
) -> RuntimeTaskRead:
    result = json.loads(task.result_json or "{}")
    return RuntimeTaskRead(
        id=task.id,
        run_id=task.run_id,
        conversation_id=conversation_id,
        conversation_title=conversation_title,
        call_id=task.call_id,
        kind=task.kind,
        status=task.status,
        pid=result.get("pid"),
        shell_version=str(result.get("shell_version") or ""),
        exit_code=result.get("exit_code"),
        elapsed_ms=result.get("elapsed_ms"),
        timed_out=bool(result.get("timed_out")),
        artifact_available=bool(result.get("artifact_path")),
        error=task.error or "",
        created_at=task.created_at,
        started_at=task.started_at,
        finished_at=task.finished_at,
    )


def _project(session: Session, project_id: str) -> Project:
    project = session.scalar(
        select(Project).where(
            Project.id == project_id,
            Project.archived_at.is_(None),
        )
    )
    if not project:
        raise HTTPException(404, "项目不存在")
    return project


def _project_task(
    session: Session,
    project_id: str,
    task_id: str,
) -> tuple[RuntimeTask, str, str]:
    _project(session, project_id)
    row = session.execute(
        select(RuntimeTask, Conversation.id, Conversation.title)
        .join(ConversationRun, ConversationRun.id == RuntimeTask.run_id)
        .join(Conversation, Conversation.id == ConversationRun.conversation_id)
        .where(
            RuntimeTask.id == task_id,
            Conversation.project_id == project_id,
        )
    ).one_or_none()
    if not row:
        raise HTTPException(404, "后台任务不存在")
    return row


@router.get("/projects/{project_id}/tasks", response_model=list[RuntimeTaskRead])
def get_project_tasks(
    project_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    session: Session = Depends(get_session),
):
    _project(session, project_id)
    rows = session.execute(
        select(RuntimeTask, Conversation.id, Conversation.title)
        .join(ConversationRun, ConversationRun.id == RuntimeTask.run_id)
        .join(Conversation, Conversation.id == ConversationRun.conversation_id)
        .where(Conversation.project_id == project_id)
        .order_by(RuntimeTask.created_at.desc(), RuntimeTask.id.desc())
        .limit(limit)
    )
    return [_task_read(task, conversation_id, title) for task, conversation_id, title in rows]


@router.post(
    "/projects/{project_id}/tasks/{task_id}/cancel",
    response_model=RuntimeTaskRead,
)
async def cancel_project_task(
    project_id: str,
    task_id: str,
    session: Session = Depends(get_session),
):
    task, _conversation_id, _title = _project_task(
        session,
        project_id,
        task_id,
    )
    await task_registry.cancel(task.run_id, task.id)
    session.expire_all()
    task, conversation_id, title = _project_task(session, project_id, task_id)
    return _task_read(task, conversation_id, title)


@router.get(
    "/projects/{project_id}/tasks/{task_id}/output",
    response_class=FileResponse,
)
def get_project_task_output(
    project_id: str,
    task_id: str,
    session: Session = Depends(get_session),
):
    task, _conversation_id, _title = _project_task(session, project_id, task_id)
    artifact_path = json.loads(task.result_json or "{}").get("artifact_path")
    if not artifact_path:
        raise HTTPException(404, "后台任务输出不存在")
    path = resolve_artifact(artifact_path)
    if not path.is_file():
        raise HTTPException(404, "后台任务输出不存在")
    return FileResponse(
        path,
        media_type="text/plain; charset=utf-8",
        filename=f"shell-task-{task.id}.log",
    )
