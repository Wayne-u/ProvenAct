import json

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.features.chat.api.schemas import (
    ConversationRunRead,
    DisplayFieldRead,
    RunEventRead,
    RuntimeTaskRead,
    ToolApprovalRead,
    ToolExecutionRead,
)
from app.features.chat.citations import mark_deleted_sources
from app.features.chat.runs.models import (
    ConversationRun,
    RunEvent,
    ToolApproval,
    ToolExecution,
    WorkspacePatch,
)
from app.features.chat.runs.audit import parse_tool_argument_audit
from app.features.chat.scope import RunScopeSnapshot, public_scope_snapshot
from app.features.chat.workspace.revert import (
    aggregate_workspace_patches,
    revertable_change_count,
)
from app.features.projects.models import Project
from app.features.tasks.models import RuntimeTask
from app.persistence.models import Conversation


TERMINAL_STATUSES = {"canceled", "succeeded", "failed"}


def json_value(value: str, fallback):
    try:
        return json.loads(value or "")
    except (TypeError, json.JSONDecodeError):
        return fallback


def active_project_run(session: Session, run_id: str) -> ConversationRun:
    run = session.scalar(
        select(ConversationRun)
        .join(Conversation, Conversation.id == ConversationRun.conversation_id)
        .join(Project, Project.id == Conversation.project_id)
        .where(ConversationRun.id == run_id, Project.archived_at.is_(None))
    )
    if not run:
        raise HTTPException(404, "运行不存在或项目已归档")
    return run


def tool_read(session: Session, execution: ToolExecution) -> ToolExecutionRead:
    result = json_value(execution.result_json, {})
    argument_audit = parse_tool_argument_audit(execution.arguments_json)
    return ToolExecutionRead(
        id=execution.id,
        call_id=execution.call_id,
        tool_name=execution.tool_name,
        display_name=result.get("display_name") or execution.tool_name,
        status=execution.status,
        summary=result.get("summary") or execution.error or "",
        elapsed_ms=execution.elapsed_ms,
        parameters=[
            DisplayFieldRead.model_validate(item)
            for item in argument_audit.model_dump(mode="json")["display"]
        ],
        results=[DisplayFieldRead.model_validate(item) for item in result.get("fields", [])],
        citations=mark_deleted_sources(session, json_value(execution.citations_json, [])),
        artifact_available=bool(result.get("artifact_path")),
        artifact_media_type=result.get("artifact_media_type"),
        artifact_byte_count=result.get("artifact_byte_count"),
        error=execution.error,
        error_code=execution.error_code,
    )


def runtime_task_read(task: RuntimeTask) -> RuntimeTaskRead:
    result = json_value(task.result_json, {})
    return RuntimeTaskRead(
        id=task.id,
        call_id=task.call_id,
        kind=task.kind,
        status=task.status,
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


def event_read(session: Session, event: RunEvent) -> RunEventRead:
    execution = (
        session.get(ToolExecution, event.tool_execution_id) if event.tool_execution_id else None
    )
    return RunEventRead(
        id=event.id,
        event_type=event.event_type,
        status=event.status,
        title=event.title,
        detail=event.detail,
        fields=[
            DisplayFieldRead.model_validate(item) for item in json_value(event.fields_json, [])
        ],
        citations=mark_deleted_sources(session, json_value(event.citations_json, [])),
        tool=tool_read(session, execution) if execution else None,
        created_at=event.created_at,
    )


def approval_read(approval: ToolApproval) -> ToolApprovalRead:
    details = json_value(approval.details_json, {})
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
        risk_types=json_value(approval.risk_types_json, []),
        targets=json_value(approval.targets_json, []),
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
    active_skill = json_value(run.active_skill_json, None)
    if active_skill:
        skill = active_skill.get("skill") or {}
        active_skill = {
            "name": skill.get("name", ""),
            "version": skill.get("version", ""),
            "source": skill.get("source", ""),
            "sha256": skill.get("sha256", ""),
            "invocation": active_skill.get("invocation", ""),
        }
    tool_execution_count = (
        session.scalar(select(func.count(ToolExecution.id)).where(ToolExecution.run_id == run.id))
        or 0
    )
    pending_approvals = list(
        session.scalars(
            select(ToolApproval)
            .where(ToolApproval.run_id == run.id, ToolApproval.status == "pending")
            .order_by(ToolApproval.created_at)
        )
    )
    workspace_patches = list(
        session.scalars(
            select(WorkspacePatch)
            .where(WorkspacePatch.run_id == run.id)
            .order_by(WorkspacePatch.created_at, WorkspacePatch.id)
        )
    )
    workspace_change_count = len(aggregate_workspace_patches(workspace_patches))
    source_change_count = revertable_change_count(workspace_patches)
    return ConversationRunRead(
        id=run.id,
        conversation_id=run.conversation_id,
        user_message_id=run.user_message_id,
        assistant_message_id=run.assistant_message_id,
        retry_of_run_id=run.retry_of_run_id,
        workspace_change_count=workspace_change_count,
        can_revert=(
            run.status in TERMINAL_STATUSES and run.reverted_at is None and source_change_count > 0
        ),
        reverted_at=run.reverted_at,
        code_validation_stale=run.code_validation_stale,
        status=run.status,
        stage=run.stage,
        generation_id=run.generation_id,
        initial_generation_id=run.initial_generation_id,
        context_epoch=run.context_epoch,
        context_used_tokens=run.context_used_tokens,
        model_profile_id=run.model_profile_id,
        thinking_effort=run.thinking_effort,
        permission_mode=run.permission_mode,
        agent_mode=run.agent_mode,
        scope=public_scope_snapshot(RunScopeSnapshot.model_validate_json(run.scope_json)),
        workspace_root=run.workspace_root,
        max_tool_calls=run.max_tool_calls,
        tool_calls_used=run.tool_calls_used,
        tool_execution_count=tool_execution_count,
        current_activity=run.current_activity,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        reasoning_tokens=run.reasoning_tokens,
        cached_input_tokens=run.cached_input_tokens,
        model_calls=run.model_calls,
        peak_input_tokens=run.peak_input_tokens,
        active_skill=active_skill,
        tool_schema_tokens=run.tool_schema_tokens,
        tool_schema_hash=run.tool_schema_hash,
        tool_protocol_version=run.tool_protocol_version,
        skill_catalog_tokens=run.skill_catalog_tokens,
        active_skill_tokens=run.active_skill_tokens,
        context_tail_tokens=run.context_tail_tokens,
        error=run.error,
        pending_approvals=[approval_read(item) for item in pending_approvals],
        created_at=run.created_at,
        updated_at=run.updated_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )
