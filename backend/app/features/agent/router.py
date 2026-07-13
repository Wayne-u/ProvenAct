from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ...database import get_session
from ...features.models.providers import provider_adapter
from ...models import Conversation, KnowledgeBase, ModelProfile, User, utcnow
from ..rag.folders import descendant_folder_ids
from .models import AgentEvent, AgentResearchSubtask, AgentTask, AgentToolExecution
from .runner import add_event
from .schemas import AgentEventRead, AgentPlanStepRead, AgentTaskCreate, AgentTaskRead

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


def _delete_task_children(session: Session, task_id: str) -> None:
    session.execute(delete(AgentToolExecution).where(AgentToolExecution.task_id == task_id))
    session.execute(delete(AgentEvent).where(AgentEvent.task_id == task_id))
    session.execute(delete(AgentResearchSubtask).where(AgentResearchSubtask.task_id == task_id))


def _reset_research(session: Session, task: AgentTask, summary: str) -> None:
    _delete_task_children(session, task.id)
    task.status = "queued"
    task.stage = "planning"
    task.tool_calls_used = 0
    task.review_round = 0
    task.input_tokens = 0
    task.output_tokens = 0
    task.plan_json = "[]"
    task.evidence_json = "[]"
    task.review_json = "{}"
    task.report_markdown = ""
    task.citations_json = "[]"
    task.error = None
    task.started_at = None
    task.finished_at = None
    task.current_step = "等待重新规划"
    add_event(session, task.id, "status", summary)


def _plan_steps(session: Session, task: AgentTask) -> list[AgentPlanStepRead]:
    rows = session.scalars(
        select(AgentResearchSubtask)
        .where(AgentResearchSubtask.task_id == task.id)
        .order_by(AgentResearchSubtask.position)
    )
    return [
        AgentPlanStepRead(
            id=item.id,
            key=item.step_key,
            title=item.title,
            depends_on=json.loads(item.depends_on_json or "[]"),
            acceptance_criteria=item.acceptance_criteria,
            status=item.status,
            supplemental=item.supplemental,
            review_round=item.review_round,
            evidence_count=len(json.loads(item.evidence_json or "[]")),
            current_activity=item.current_activity,
            error=item.error,
        )
        for item in rows
    ]


def _read(session: Session, task: AgentTask) -> AgentTaskRead:
    steps = _plan_steps(session, task)
    return AgentTaskRead(
        id=task.id,
        knowledge_base_id=task.knowledge_base_id,
        conversation_id=task.conversation_id,
        model_profile_id=task.model_profile_id,
        title=task.title,
        objective=task.objective,
        status=task.status,
        stage=task.stage,
        thinking_effort=task.thinking_effort,
        max_parallel_agents=task.max_parallel_agents,
        active_agent_count=min(
            task.max_parallel_agents,
            sum(item.status in {"researching", "reviewing", "retrying"} for item in steps),
        ),
        max_tool_calls=task.max_tool_calls,
        max_minutes=task.max_minutes,
        tool_calls_used=task.tool_calls_used,
        review_round=task.review_round,
        input_tokens=task.input_tokens,
        output_tokens=task.output_tokens,
        current_step=task.current_step,
        plan=json.loads(task.plan_json or "[]"),
        plan_steps=steps,
        report_markdown=task.report_markdown,
        citations=json.loads(task.citations_json or "[]"),
        error=task.error,
        retrieval_folder_ids=json.loads(task.retrieval_folder_ids_json or "[]"),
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
    try:
        descendant_folder_ids(session, body.knowledge_base_id, body.retrieval_folder_ids)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    is_local = provider_adapter(profile.provider, profile.base_url).is_local
    task = AgentTask(
        user_id=user.id,
        knowledge_base_id=body.knowledge_base_id,
        conversation_id=body.conversation_id,
        model_profile_id=profile.id,
        title=body.title or body.objective.strip()[:40],
        objective=body.objective.strip(),
        thinking_effort=body.thinking_effort,
        max_parallel_agents=1 if is_local else body.max_parallel_agents,
        max_tool_calls=body.max_tool_calls,
        max_minutes=body.max_minutes,
        retrieval_folder_ids_json=json.dumps(body.retrieval_folder_ids),
    )
    session.add(task)
    session.flush()
    add_event(
        session,
        task.id,
        "status",
        "Agent 任务已创建并进入队列",
        {"parallel_agents": task.max_parallel_agents, "local_model": is_local},
    )
    session.commit()
    return _read(session, task)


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
    return [
        _read(session, item)
        for item in session.scalars(query.order_by(AgentTask.updated_at.desc()))
    ]


@router.get("/tasks/{task_id}", response_model=AgentTaskRead)
def get_task(task_id: str, request: Request, session: Session = Depends(get_session)):
    return _read(session, _task(session, task_id, _user(request).id))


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
    task.current_step = "已暂停，等待在途 Agent 完成"
    add_event(session, task.id, "status", "任务已暂停")
    session.commit()
    return _read(session, task)


@router.post("/tasks/{task_id}/resume", response_model=AgentTaskRead)
def resume_task(task_id: str, request: Request, session: Session = Depends(get_session)):
    task = _task(session, task_id, _user(request).id)
    if task.status != "paused":
        raise HTTPException(409, "只有暂停任务可以继续")
    task.status = "queued"
    task.started_at = utcnow()
    task.current_step = "等待继续"
    add_event(session, task.id, "status", "任务已继续")
    session.commit()
    return _read(session, task)


@router.post("/tasks/{task_id}/retry", response_model=AgentTaskRead)
def retry_task(task_id: str, request: Request, session: Session = Depends(get_session)):
    task = _task(session, task_id, _user(request).id)
    if task.status != "failed":
        raise HTTPException(409, "只有失败任务可以重试")
    failed_subtasks = list(
        session.scalars(
            select(AgentResearchSubtask).where(
                AgentResearchSubtask.task_id == task.id,
                AgentResearchSubtask.status == "failed",
            )
        )
    )
    for item in failed_subtasks:
        item.status = "retrying" if json.loads(item.messages_json or "[]") else "pending"
        item.error = None
        item.finished_at = None
        item.current_activity = "等待手动重试"
    task.status = "queued"
    task.error = None
    task.finished_at = None
    task.current_step = "等待重试失败阶段"
    add_event(session, task.id, "status", "失败阶段已重新进入队列")
    session.commit()
    return _read(session, task)


@router.post("/tasks/{task_id}/regenerate-report", response_model=AgentTaskRead)
def regenerate_report(task_id: str, request: Request, session: Session = Depends(get_session)):
    task = _task(session, task_id, _user(request).id)
    if task.status != "succeeded":
        raise HTTPException(409, "只有已完成任务可以重新研究")
    _reset_research(session, task, "已清空旧研究，开始重新规划")
    session.commit()
    return _read(session, task)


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
    return _read(session, task)


@router.delete("/tasks/{task_id}", status_code=204)
def remove_task(task_id: str, request: Request, session: Session = Depends(get_session)):
    task = _task(session, task_id, _user(request).id)
    if task.status in {"queued", "running", "canceling"}:
        raise HTTPException(409, "运行中的任务不能删除")
    _delete_task_children(session, task.id)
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
