from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...persistence.database import SessionLocal, get_session
from ...persistence.models import Conversation, Message, ModelProfile, utcnow
from ...runtime.tool_artifacts import stage_run_artifact_cleanup
from ..projects.models import Project
from .citations import mark_deleted_sources
from .memory_schema import (
    ConversationMemoryV2,
    remove_memory_sources,
)
from .models import (
    ACTIVE_RUN_STATUSES,
    ConversationRun,
    ResearchStep,
    RunEvent,
    ToolApproval,
    ToolExecution,
)
from .schemas import (
    ConversationRunRead,
    DisplayFieldRead,
    ResearchStepRead,
    RunAccepted,
    RunCreate,
    RunEventRead,
    ToolExecutionRead,
    ToolApprovalRead,
)
from .run_creation import create_conversation_run
from .run_lifecycle import mark_run_canceled
from .scope import RunScopeSnapshot, ScopeError, validate_persisted_scope
from .run_events import add_event
from .run_locking import claim_run_project_write

router = APIRouter(tags=["conversation-runs"])
TERMINAL_STATUSES = {"canceled", "succeeded", "failed"}
logger = logging.getLogger(__name__)


def _json(value: str, fallback):
    try:
        return json.loads(value or "")
    except (TypeError, json.JSONDecodeError):
        return fallback


def _active_project_run(session: Session, run_id: str) -> ConversationRun:
    run = session.scalar(
        select(ConversationRun)
        .join(Conversation, Conversation.id == ConversationRun.conversation_id)
        .join(Project, Project.id == Conversation.project_id)
        .where(
            ConversationRun.id == run_id,
            Project.archived_at.is_(None),
        )
    )
    if not run:
        raise HTTPException(404, "运行不存在或项目已归档")
    return run


def _tool_read(session: Session, execution: ToolExecution) -> ToolExecutionRead:
    result = _json(execution.result_json, {})
    display_name = result.get("display_name") or execution.tool_name
    parameters = [
        DisplayFieldRead.model_validate(item) for item in _json(execution.arguments_json, [])
    ]
    results = [DisplayFieldRead.model_validate(item) for item in result.get("fields", [])]
    summary = result.get("summary") or execution.error or ""
    return ToolExecutionRead(
        id=execution.id,
        call_id=execution.call_id,
        tool_name=execution.tool_name,
        display_name=display_name,
        status=execution.status,
        summary=summary,
        elapsed_ms=execution.elapsed_ms,
        parameters=parameters,
        results=results,
        citations=mark_deleted_sources(session, _json(execution.citations_json, [])),
        error=execution.error,
    )


def _event_read(session: Session, event: RunEvent) -> RunEventRead:
    execution = (
        session.get(ToolExecution, event.tool_execution_id) if event.tool_execution_id else None
    )
    return RunEventRead(
        id=event.id,
        event_type=event.event_type,
        status=event.status,
        title=event.title,
        detail=event.detail,
        step_id=event.step_id,
        fields=[DisplayFieldRead.model_validate(item) for item in _json(event.fields_json, [])],
        citations=mark_deleted_sources(session, _json(event.citations_json, [])),
        tool=_tool_read(session, execution) if execution else None,
        created_at=event.created_at,
    )


def _approval_read(approval: ToolApproval) -> ToolApprovalRead:
    details = _json(approval.details_json, {})
    requests = details.get("permission_requests") or []
    execution_context = details.get("execution_context") or {}
    shell_plan = execution_context.get("shell_plan") or {}
    first_details = requests[0].get("details") if requests else {}
    command = shell_plan.get("command") or " ".join(first_details.get("argv") or [])
    return ToolApprovalRead(
        id=approval.id,
        call_id=approval.call_id,
        tool_name=approval.tool_name,
        status=approval.status,
        decision=approval.decision,
        reason=approval.reason,
        risk_types=_json(approval.risk_types_json, []),
        targets=_json(approval.targets_json, []),
        command=command,
        cwd=shell_plan.get("cwd") or first_details.get("cwd") or ".",
        permission_requests=requests,
        plan_hash=shell_plan.get("plan_sha256") or "",
        policy_hash=execution_context.get("policy_hash") or "",
        can_grant_conversation=(
            len(str(execution_context.get("policy_hash") or "")) == 64
            and any(request.get("always_patterns") for request in requests)
        ),
    )


def run_read(session: Session, run: ConversationRun) -> ConversationRunRead:
    steps = list(
        session.scalars(
            select(ResearchStep)
            .where(ResearchStep.run_id == run.id)
            .order_by(ResearchStep.position)
        )
    )
    active_agents = session.scalar(
        select(func.count())
        .select_from(ResearchStep)
        .where(
            ResearchStep.run_id == run.id,
            ResearchStep.status.in_({"running", "reviewing_active"}),
        )
    )
    pending_approvals = list(
        session.scalars(
            select(ToolApproval)
            .where(ToolApproval.run_id == run.id, ToolApproval.status == "pending")
            .order_by(ToolApproval.created_at)
        )
    )
    return ConversationRunRead(
        id=run.id,
        conversation_id=run.conversation_id,
        user_message_id=run.user_message_id,
        assistant_message_id=run.assistant_message_id,
        mode=run.mode,
        status=run.status,
        stage=run.stage,
        model_profile_id=run.model_profile_id,
        thinking_effort=run.thinking_effort,
        scope=RunScopeSnapshot.model_validate_json(run.scope_json).model_dump(mode="json"),
        workspace_root=run.workspace_root,
        max_parallel_agents=run.max_parallel_agents,
        max_tool_calls=run.max_tool_calls,
        tool_calls_used=run.tool_calls_used,
        current_activity=run.current_activity,
        report_summary=run.report_summary,
        has_evidence_gaps=run.has_evidence_gaps,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        reasoning_tokens=run.reasoning_tokens,
        cached_input_tokens=run.cached_input_tokens,
        model_calls=run.model_calls,
        peak_input_tokens=run.peak_input_tokens,
        error=run.error,
        active_agent_count=active_agents or 0,
        pending_approvals=[_approval_read(item) for item in pending_approvals],
        steps=[
            ResearchStepRead(
                id=step.id,
                key=step.step_key,
                title=step.title,
                position=step.position,
                depends_on=_json(step.depends_on_json, []),
                acceptance_criteria=step.acceptance_criteria,
                status=step.status,
                supplemental=step.supplemental,
                evidence_count=len(_json(step.evidence_json, [])),
                current_activity=step.current_activity,
                result_summary=_json(step.result_json, {}).get("summary", ""),
                termination_reason=_json(step.result_json, {}).get("termination_reason", ""),
                review_summary=_json(step.review_json, {}).get("summary", ""),
                missing_evidence=_json(step.review_json, {}).get("missing_evidence", []),
            )
            for step in steps
        ],
        created_at=run.created_at,
        updated_at=run.updated_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


@router.post("/conversations/{conversation_id}/runs", response_model=RunAccepted, status_code=202)
def create_run(conversation_id: str, body: RunCreate, session: Session = Depends(get_session)):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    try:
        run = create_conversation_run(session, conversation, body)
    except ScopeError as exc:
        raise HTTPException(
            exc.status_code,
            {"code": exc.code, "message": str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "当前会话已有运行中的任务") from exc
    session.refresh(run)
    return RunAccepted(
        run=run_read(session, run),
        user_message_id=run.user_message_id,
        assistant_message_id=run.assistant_message_id,
    )


@router.get("/runs/{run_id}", response_model=ConversationRunRead)
def get_run(run_id: str, session: Session = Depends(get_session)):
    run = _active_project_run(session, run_id)
    return run_read(session, run)


@router.get("/runs/{run_id}/events", response_model=list[RunEventRead])
def get_events(
    run_id: str,
    after_id: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
):
    _active_project_run(session, run_id)
    events = list(
        session.scalars(
            select(RunEvent)
            .where(RunEvent.run_id == run_id, RunEvent.id > after_id)
            .order_by(RunEvent.id)
        )
    )
    return [_event_read(session, event) for event in events]


def _sse(event: str, payload: object) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


async def _stream(run_id: str, after_id: int):
    last_id = after_id
    while True:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            if not run:
                yield _sse("error", {"message": "运行不存在"})
                return
            events = list(
                session.scalars(
                    select(RunEvent)
                    .where(RunEvent.run_id == run_id, RunEvent.id > last_id)
                    .order_by(RunEvent.id)
                )
            )
            for item in events:
                event = _event_read(session, item)
                last_id = item.id
                yield _sse(item.event_type, event.model_dump(mode="json"))
            if run.status in TERMINAL_STATUSES and not events:
                return
        await asyncio.sleep(0.35)


@router.get("/runs/{run_id}/stream")
def stream_run(run_id: str, after_id: int = Query(default=0, ge=0)):
    with SessionLocal() as session:
        _active_project_run(session, run_id)
    return StreamingResponse(_stream(run_id, after_id), media_type="text/event-stream")


@router.post("/runs/{run_id}/cancel", response_model=ConversationRunRead)
def cancel_run(run_id: str, session: Session = Depends(get_session)):
    claim_run_project_write(session, run_id)
    run = _active_project_run(session, run_id)
    if run.status in TERMINAL_STATUSES:
        return run_read(session, run)
    if run.status != "running":
        mark_run_canceled(session, run, session.get(Message, run.assistant_message_id))
    else:
        run.status = "canceling"
        run.current_activity = "正在取消"
    session.commit()
    if run.mode == "chat" and run.status == "canceling":
        from ...runtime.worker import worker

        if not worker.cancel_conversation_run(run.id):
            mark_run_canceled(session, run, session.get(Message, run.assistant_message_id))
            session.commit()
    elif run.mode == "deep_research" and run.status == "canceling":
        from ..research.scheduler import cancel_research_action

        cancel_research_action(run.id)
    return run_read(session, run)


@router.post("/runs/{run_id}/restart", response_model=ConversationRunRead)
def restart_run(run_id: str, session: Session = Depends(get_session)):
    claim_run_project_write(session, run_id)
    run = _active_project_run(session, run_id)
    conversation = session.get(Conversation, run.conversation_id)
    if not conversation:
        raise HTTPException(409, "运行所属项目或消息不存在")
    session.refresh(run)
    if run.status not in TERMINAL_STATUSES:
        raise HTTPException(409, "运行中的任务不能重新开始")
    other_active_run = session.scalar(
        select(ConversationRun.id)
        .where(
            ConversationRun.conversation_id == run.conversation_id,
            ConversationRun.id != run.id,
            ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
        )
        .limit(1)
    )
    if other_active_run:
        raise HTTPException(409, "该对话已有活动运行，不能重新开始旧运行")
    user_message = session.get(Message, run.user_message_id)
    if not user_message:
        raise HTTPException(409, "运行所属项目或消息不存在")
    profile = session.get(ModelProfile, run.model_profile_id)
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise HTTPException(409, "运行使用的对话模型配置已失效")
    try:
        snapshot = RunScopeSnapshot.model_validate_json(run.scope_json)
        workspace = validate_persisted_scope(
            session,
            conversation.project_id,
            snapshot,
            run.workspace_root,
        )
    except ScopeError as exc:
        raise HTTPException(
            exc.status_code,
            {"code": exc.code, "message": str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(409, "运行作用域快照无效") from exc
    assistant = session.get(Message, run.assistant_message_id)
    if not assistant:
        raise HTTPException(409, "运行所属回复不存在")
    try:
        memory = ConversationMemoryV2.model_validate_json(conversation.memory_json)
    except ValueError as exc:
        raise HTTPException(409, "对话记忆快照无效") from exc
    memory_json = conversation.memory_json
    memory_boundary = conversation.memory_until_message_id
    memory_revision = conversation.memory_revision
    updated_memory = remove_memory_sources(memory, {assistant.id}).model_dump_json()
    memory_update = session.execute(
        update(Conversation)
        .where(
            Conversation.id == conversation.id,
            Conversation.memory_json == memory_json,
            Conversation.memory_until_message_id == memory_boundary,
            Conversation.memory_revision == memory_revision,
        )
        .values(
            memory_json=updated_memory,
            memory_revision=memory_revision + 1,
            updated_at=utcnow(),
        )
    )
    if memory_update.rowcount != 1:
        session.rollback()
        raise HTTPException(409, "对话记忆在重启期间已更新，请重试")
    run.attempt_revision += 1
    session.flush()
    session.execute(delete(RunEvent).where(RunEvent.run_id == run.id))
    session.execute(delete(ToolExecution).where(ToolExecution.run_id == run.id))
    session.execute(delete(ToolApproval).where(ToolApproval.run_id == run.id))
    session.execute(delete(ResearchStep).where(ResearchStep.run_id == run.id))
    assistant.content = ""
    assistant.citations_json = "[]"
    assistant.report_summary = ""
    assistant.status = "queued"
    assistant.error = None
    run.status = "queued"
    run.stage = "queued"
    run.tool_calls_used = 0
    run.current_activity = "等待执行"
    run.report_summary = ""
    run.global_review_json = "{}"
    run.has_evidence_gaps = False
    run.input_tokens = 0
    run.output_tokens = 0
    run.reasoning_tokens = 0
    run.cached_input_tokens = 0
    run.model_calls = 0
    run.peak_input_tokens = 0
    run.tool_current_tokens = 0
    run.tool_checkpoint_json = "{}"
    run.scope_json = snapshot.model_dump_json()
    run.workspace_root = str(workspace.root)
    run.error = None
    run.started_at = None
    run.finished_at = None
    add_event(session, run.id, "accepted", "运行已重新创建", status="queued")
    session.flush()
    artifact_cleanup = stage_run_artifact_cleanup(run.id, run.attempt_revision)
    try:
        session.commit()
    except Exception:
        session.rollback()
        artifact_cleanup.restore()
        raise
    try:
        artifact_cleanup.discard()
    except OSError:
        logger.exception(
            "Run artifact cleanup deferred to startup recovery",
            extra={"run_id": run.id, "revision": run.attempt_revision},
        )
    return run_read(session, run)
