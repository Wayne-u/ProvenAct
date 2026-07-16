from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...persistence.database import SessionLocal, get_session
from ...persistence.models import Conversation, KnowledgeBase, Message, ModelProfile, utcnow
from ...runtime.context import context_limits, serialized_tokens
from ...runtime.tool_artifacts import delete_run_artifacts
from ...runtime.workspace.paths import Workspace, WorkspacePathError
from ..rag.folders import descendant_folder_ids
from .context_budget import prepare_chat_context
from .memory_schema import (
    ConversationMemoryV2,
    remove_memory_sources,
)
from .models import ConversationRun, ResearchStep, RunEvent, ToolApproval, ToolExecution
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
from .service import add_event
from ..tools.workspace_tools import chat_workspace_tools

router = APIRouter(tags=["conversation-runs"])
TERMINAL_STATUSES = {"canceled", "succeeded", "failed"}


def _json(value: str, fallback):
    try:
        return json.loads(value or "")
    except (TypeError, json.JSONDecodeError):
        return fallback


def _folder_ids(
    session: Session, conversation: Conversation, requested_ids: list[str]
) -> list[str]:
    folder_ids = list(dict.fromkeys(requested_ids))
    try:
        descendant_folder_ids(session, conversation.knowledge_base_id, folder_ids)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return folder_ids


def _tool_read(execution: ToolExecution) -> ToolExecutionRead:
    result = _json(execution.result_json, {})
    display_name = result.get("display_name") or execution.tool_name
    parameters = [
        DisplayFieldRead.model_validate(item) for item in _json(execution.arguments_json, [])
    ]
    results = [DisplayFieldRead.model_validate(item) for item in result.get("fields", [])]
    summary = result.get("summary") or execution.error or ""
    if execution.tool_name == "submit_research_step":
        display_name = "提前结束检索并提交评审"
        parameters = [field for field in parameters if field.label != "摘要"]
        results = [field for field in results if field.label != "摘要"]
        step_result = next(
            (
                field.value
                for field in results
                if field.label == "步骤结果" and isinstance(field.value, str)
            ),
            None,
        )
        if step_result:
            summary = step_result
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
        citations=_json(execution.citations_json, []),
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
        citations=_json(event.citations_json, []),
        tool=_tool_read(execution) if execution else None,
        created_at=event.created_at,
    )


def _approval_read(approval: ToolApproval) -> ToolApprovalRead:
    details = _json(approval.details_json, {})
    return ToolApprovalRead(
        id=approval.id,
        call_id=approval.call_id,
        tool_name=approval.tool_name,
        status=approval.status,
        reason=approval.reason,
        risk_types=_json(approval.risk_types_json, []),
        targets=_json(approval.targets_json, []),
        argv=details.get("argv", []),
        cwd=details.get("cwd", "."),
        rule_scope=details.get("rule_scope", ""),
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
        retrieval_folder_ids=_json(run.retrieval_folder_ids_json, []),
        code_tools_enabled=run.code_tools_enabled,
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
    profile = (
        session.get(ModelProfile, body.chat_profile_id)
        if body.chat_profile_id
        else session.get(ModelProfile, conversation.chat_profile_id)
    )
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise HTTPException(422, "对话模型配置无效")
    folder_ids = _folder_ids(session, conversation, body.retrieval_folder_ids)
    workspace_root = None
    workspace = None
    if body.code_tools_enabled:
        if not body.workspace_root:
            raise HTTPException(422, "启用代码工具时必须选择工作区")
        try:
            workspace = Workspace.open(body.workspace_root)
            workspace_root = str(workspace.root)
        except WorkspacePathError as exc:
            raise HTTPException(422, str(exc)) from exc
    elif body.workspace_root:
        raise HTTPException(422, "未启用代码工具时不能设置工作区")
    try:
        if body.mode == "chat":
            knowledge_base = session.get(KnowledgeBase, conversation.knowledge_base_id)
            if not knowledge_base:
                raise ValueError("知识库不存在")
            prepare_chat_context(
                session,
                knowledge_base=knowledge_base,
                conversation=conversation,
                profile=profile,
                current_content=body.content,
                thinking_effort=body.thinking_effort,
                folder_ids=folder_ids,
                require_tools_available=False,
                extra_tools=(
                    tuple(chat_workspace_tools(workspace)) if workspace is not None else ()
                ),
            )
        else:
            input_limit = context_limits(
                profile,
                "deep",
                body.thinking_effort,
                tools_enabled=False,
            ).input_tokens
            if serialized_tokens([{"role": "user", "content": body.content}]) > input_limit:
                raise ValueError("当前消息超过模型输入上限")
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    user_message = Message(
        conversation_id=conversation.id,
        role="user",
        content=body.content,
        retrieval_folder_ids_json=json.dumps(folder_ids),
    )
    assistant = Message(
        conversation_id=conversation.id,
        role="assistant",
        content="",
        model_label=f"{profile.name} · {profile.model}",
        status="queued",
    )
    session.add_all([user_message, assistant])
    session.flush()
    settings = get_settings()
    run = ConversationRun(
        conversation_id=conversation.id,
        user_message_id=user_message.id,
        assistant_message_id=assistant.id,
        mode=body.mode,
        model_profile_id=profile.id,
        thinking_effort=body.thinking_effort,
        retrieval_folder_ids_json=json.dumps(folder_ids),
        code_tools_enabled=body.code_tools_enabled,
        workspace_root=workspace_root,
        max_parallel_agents=body.max_parallel_agents,
        max_tool_calls=(
            settings.chat_tool_max_calls if body.mode == "chat" else body.max_tool_calls
        ),
    )
    session.add(run)
    session.flush()
    add_event(session, run.id, "accepted", "运行已创建", status="queued")
    conversation.chat_profile_id = profile.id
    conversation.thinking_enabled = body.thinking_effort != "off"
    conversation.thinking_effort = (
        body.thinking_effort if body.thinking_effort != "off" else conversation.thinking_effort
    )
    if conversation.title in {"新对话", "知识库问答"}:
        conversation.title = " ".join(body.content.split())[:32]
    conversation.updated_at = utcnow()
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "当前会话已有运行中的任务") from exc
    session.refresh(run)
    return RunAccepted(
        run=run_read(session, run),
        user_message_id=user_message.id,
        assistant_message_id=assistant.id,
    )


@router.get("/runs/{run_id}", response_model=ConversationRunRead)
def get_run(run_id: str, session: Session = Depends(get_session)):
    run = session.get(ConversationRun, run_id)
    if not run:
        raise HTTPException(404, "运行不存在")
    return run_read(session, run)


@router.get("/runs/{run_id}/events", response_model=list[RunEventRead])
def get_events(
    run_id: str,
    after_id: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
):
    if not session.get(ConversationRun, run_id):
        raise HTTPException(404, "运行不存在")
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
        if not session.get(ConversationRun, run_id):
            raise HTTPException(404, "运行不存在")
    return StreamingResponse(_stream(run_id, after_id), media_type="text/event-stream")


@router.post("/runs/{run_id}/cancel", response_model=ConversationRunRead)
def cancel_run(run_id: str, session: Session = Depends(get_session)):
    run = session.get(ConversationRun, run_id)
    if not run:
        raise HTTPException(404, "运行不存在")
    if run.status in TERMINAL_STATUSES:
        return run_read(session, run)
    run.status = "canceling" if run.status == "running" else "canceled"
    run.current_activity = "正在取消" if run.status == "canceling" else "已取消"
    if run.status == "canceled":
        run.finished_at = utcnow()
        assistant = session.get(Message, run.assistant_message_id)
        if assistant:
            assistant.status = "canceled"
        session.execute(
            update(ToolApproval)
            .where(ToolApproval.run_id == run.id, ToolApproval.status == "pending")
            .values(status="canceled", decided_at=utcnow())
        )
        run.tool_checkpoint_json = "{}"
    session.commit()
    if run.mode == "deep_research" and run.status == "canceling":
        from ..research.scheduler import cancel_research_action

        cancel_research_action(run.id)
    return run_read(session, run)


@router.post("/runs/{run_id}/restart", response_model=ConversationRunRead)
def restart_run(run_id: str, session: Session = Depends(get_session)):
    run = session.get(ConversationRun, run_id)
    if not run:
        raise HTTPException(404, "运行不存在")
    if run.status not in TERMINAL_STATUSES:
        raise HTTPException(409, "运行中的任务不能重新开始")
    delete_run_artifacts([run.id])
    session.execute(delete(RunEvent).where(RunEvent.run_id == run.id))
    session.execute(delete(ToolExecution).where(ToolExecution.run_id == run.id))
    session.execute(delete(ToolApproval).where(ToolApproval.run_id == run.id))
    session.execute(delete(ResearchStep).where(ResearchStep.run_id == run.id))
    assistant = session.get(Message, run.assistant_message_id)
    if assistant:
        conversation = session.get(Conversation, run.conversation_id)
        if conversation:
            memory = ConversationMemoryV2.model_validate_json(conversation.memory_json)
            conversation.memory_json = remove_memory_sources(
                memory, {assistant.id}
            ).model_dump_json()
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
    run.error = None
    run.started_at = None
    run.finished_at = None
    add_event(session, run.id, "accepted", "运行已重新创建", status="queued")
    session.commit()
    return run_read(session, run)
