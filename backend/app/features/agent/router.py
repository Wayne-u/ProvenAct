from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ...database import get_session
from ...models import Conversation, KnowledgeBase, ModelProfile, User, utcnow
from .models import AgentEvent, AgentTask, AgentToolExecution
from .runner import add_event
from .schemas import AgentEventRead, AgentTaskCreate, AgentTaskRead


router = APIRouter(prefix="/agent", tags=["agent"])


def _user(request: Request) -> User:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "未登录")
    return user


def _task(session: Session, task_id: str, user_id: str) -> AgentTask:
    task = session.get(AgentTask, task_id)
    if not task or task.user_id != user_id:
        raise HTTPException(404, "Agent 任务不存在")
    return task


def _reset_research(session: Session, task: AgentTask, summary: str) -> None:
    session.execute(delete(AgentEvent).where(AgentEvent.task_id == task.id))
    session.execute(delete(AgentToolExecution).where(AgentToolExecution.task_id == task.id))
    task.status = "queued"
    task.tool_calls_used = 0
    task.step_count = 0
    task.no_new_evidence_count = 0
    task.plan_json = "[]"
    task.messages_json = "[]"
    task.evidence_json = "[]"
    task.report_markdown = ""
    task.citations_json = "[]"
    task.error = None
    task.started_at = None
    task.finished_at = None
    task.current_step = "等待重新研究"
    add_event(session, task.id, "status", summary)


def _read(task: AgentTask) -> AgentTaskRead:
    return AgentTaskRead(
        id=task.id,
        knowledge_base_id=task.knowledge_base_id,
        conversation_id=task.conversation_id,
        model_profile_id=task.model_profile_id,
        title=task.title,
        objective=task.objective,
        status=task.status,
        thinking_effort=task.thinking_effort,
        max_tool_calls=task.max_tool_calls,
        max_steps=task.max_steps,
        max_minutes=task.max_minutes,
        tool_calls_used=task.tool_calls_used,
        step_count=task.step_count,
        current_step=task.current_step,
        plan=json.loads(task.plan_json),
        report_markdown=task.report_markdown,
        citations=json.loads(task.citations_json),
        error=task.error,
        created_at=task.created_at,
        updated_at=task.updated_at,
    )


@router.post("/tasks", response_model=AgentTaskRead, status_code=201)
def create_task(
    body: AgentTaskCreate,
    request: Request,
    session: Session = Depends(get_session),
):
    user = _user(request)
    if not session.get(KnowledgeBase, body.knowledge_base_id):
        raise HTTPException(404, "知识库不存在")
    conversation = session.get(Conversation, body.conversation_id) if body.conversation_id else None
    if conversation and conversation.knowledge_base_id != body.knowledge_base_id:
        raise HTTPException(422, "来源会话不属于当前知识库")
    profile_id = body.model_profile_id or (conversation.chat_profile_id if conversation else None)
    profile = (
        session.get(ModelProfile, profile_id)
        if profile_id
        else session.scalar(
            select(ModelProfile).where(
                ModelProfile.kind == "chat", ModelProfile.is_default.is_(True)
            )
        )
    )
    if not profile or profile.kind != "chat":
        raise HTTPException(422, "Agent 对话模型无效")
    task = AgentTask(
        user_id=user.id,
        knowledge_base_id=body.knowledge_base_id,
        conversation_id=body.conversation_id,
        model_profile_id=profile.id,
        title=body.title or body.objective.strip()[:40],
        objective=body.objective.strip(),
        thinking_effort=body.thinking_effort,
        max_tool_calls=body.max_tool_calls,
        max_steps=body.max_steps,
        max_minutes=body.max_minutes,
    )
    session.add(task)
    session.flush()
    add_event(session, task.id, "status", "Agent 任务已创建并进入队列")
    session.commit()
    return _read(task)


@router.get("/tasks", response_model=list[AgentTaskRead])
def list_tasks(
    request: Request,
    knowledge_base_id: str | None = None,
    session: Session = Depends(get_session),
):
    user = _user(request)
    query = select(AgentTask).where(AgentTask.user_id == user.id)
    if knowledge_base_id:
        query = query.where(AgentTask.knowledge_base_id == knowledge_base_id)
    return [_read(item) for item in session.scalars(query.order_by(AgentTask.updated_at.desc()))]


@router.get("/tasks/{task_id}", response_model=AgentTaskRead)
def get_task(task_id: str, request: Request, session: Session = Depends(get_session)):
    return _read(_task(session, task_id, _user(request).id))


@router.get("/tasks/{task_id}/events", response_model=list[AgentEventRead])
def get_events(
    task_id: str,
    request: Request,
    after_sequence: int = 0,
    session: Session = Depends(get_session),
):
    task = _task(session, task_id, _user(request).id)
    events = session.scalars(
        select(AgentEvent)
        .where(AgentEvent.task_id == task.id, AgentEvent.sequence > after_sequence)
        .order_by(AgentEvent.sequence)
        .limit(500)
    )
    return [
        AgentEventRead(
            id=item.id,
            sequence=item.sequence,
            event_type=item.event_type,
            summary=item.summary,
            payload=json.loads(item.payload_json),
            created_at=item.created_at,
        )
        for item in events
    ]


@router.post("/tasks/{task_id}/pause", response_model=AgentTaskRead)
def pause_task(task_id: str, request: Request, session: Session = Depends(get_session)):
    task = _task(session, task_id, _user(request).id)
    if task.status not in {"queued", "running"}:
        raise HTTPException(409, "当前任务不能暂停")
    task.status = "paused"
    task.current_step = "已暂停"
    add_event(session, task.id, "status", "任务已暂停")
    session.commit()
    return _read(task)


@router.post("/tasks/{task_id}/resume", response_model=AgentTaskRead)
def resume_task(task_id: str, request: Request, session: Session = Depends(get_session)):
    task = _task(session, task_id, _user(request).id)
    if task.status != "paused":
        raise HTTPException(409, "只有暂停任务可以继续")
    task.status = "queued"
    task.current_step = "等待继续"
    add_event(session, task.id, "status", "任务已继续")
    session.commit()
    return _read(task)


@router.post("/tasks/{task_id}/retry", response_model=AgentTaskRead)
def retry_task(task_id: str, request: Request, session: Session = Depends(get_session)):
    task = _task(session, task_id, _user(request).id)
    if task.status != "failed":
        raise HTTPException(409, "只有失败任务可以重试")
    _reset_research(session, task, "失败任务已清空旧记录并重新进入队列")
    session.commit()
    return _read(task)


@router.post("/tasks/{task_id}/regenerate-report", response_model=AgentTaskRead)
def regenerate_report(task_id: str, request: Request, session: Session = Depends(get_session)):
    task = _task(session, task_id, _user(request).id)
    if task.status != "succeeded" or not json.loads(task.evidence_json):
        raise HTTPException(409, "当前任务没有可用于重新生成报告的证据")
    _reset_research(session, task, "已清空旧计划与执行记录，开始重新研究并生成报告")
    session.commit()
    return _read(task)


@router.post("/tasks/{task_id}/cancel", response_model=AgentTaskRead)
def cancel_task(task_id: str, request: Request, session: Session = Depends(get_session)):
    task = _task(session, task_id, _user(request).id)
    if task.status not in {"queued", "running", "paused"}:
        raise HTTPException(409, "当前任务不能取消")
    task.status = "canceling" if task.status == "running" else "canceled"
    task.current_step = "正在取消" if task.status == "canceling" else "已取消"
    if task.status == "canceled":
        task.finished_at = utcnow()
    add_event(session, task.id, "status", task.current_step)
    session.commit()
    return _read(task)


@router.delete("/tasks/{task_id}", status_code=204)
def remove_task(task_id: str, request: Request, session: Session = Depends(get_session)):
    task = _task(session, task_id, _user(request).id)
    if task.status in {"queued", "running", "canceling"}:
        raise HTTPException(409, "运行中的任务不能删除")
    session.execute(delete(AgentEvent).where(AgentEvent.task_id == task.id))
    session.execute(delete(AgentToolExecution).where(AgentToolExecution.task_id == task.id))
    session.delete(task)
    session.commit()


@router.get("/tasks/{task_id}/report.md")
def download_report(task_id: str, request: Request, session: Session = Depends(get_session)):
    task = _task(session, task_id, _user(request).id)
    if not task.report_markdown:
        raise HTTPException(404, "报告尚未生成")
    filename = "agent-report-" + task.id[:8] + ".md"
    return Response(
        task.report_markdown,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
