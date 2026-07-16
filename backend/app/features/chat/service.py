from __future__ import annotations

import json
import logging
import time
from typing import Any

from sqlalchemy import delete, select, update

from ...core.config import get_settings
from ...persistence.database import SessionLocal
from ...persistence.models import (
    Conversation,
    Message,
    ModelProfile,
    utcnow,
)
from ...runtime.tool_artifacts import artifact_writer, delete_run_artifacts
from ...runtime.tool_contracts import DisplayField, ToolContext
from ...runtime.tool_loop import run_tool_loop
from ...runtime.tool_runtime import ToolRuntime
from ...runtime.tool_state import ToolActivity, ToolLoopState
from ...runtime.usage import add_model_usage
from ..models.client import ModelClient
from ..tools.command_policy import CommandToolPolicy
from .citations import used_citations
from .memory import MemoryMaintenanceResult, maintain_conversation_memory
from .models import ConversationRun, ResearchStep, RunEvent, ToolApproval, ToolExecution
from .scope import RunScopeSnapshot, knowledge_tool_scopes, validate_persisted_scope
from .tool_finalizer import finalize_chat_answer
from .tool_session import prepare_chat_tool_session

logger = logging.getLogger(__name__)


def _set_loop_usage(run: ConversationRun, state: ToolLoopState) -> None:
    run.input_tokens = state.input_tokens
    run.output_tokens = state.output_tokens
    run.reasoning_tokens = state.reasoning_tokens
    run.cached_input_tokens = state.cached_input_tokens
    run.model_calls = state.model_calls
    run.peak_input_tokens = state.peak_input_tokens


def _field_dicts(fields: list[DisplayField]) -> list[dict[str, Any]]:
    return [{"label": item.label, "value": item.value} for item in fields]


def add_event(
    session,
    run_id: str,
    event_type: str,
    title: str,
    *,
    status: str = "succeeded",
    detail: str = "",
    step_id: str | None = None,
    tool_execution_id: str | None = None,
    fields: list[dict[str, Any]] | None = None,
    citations: list[dict[str, Any]] | None = None,
) -> RunEvent:
    event = RunEvent(
        run_id=run_id,
        event_type=event_type,
        status=status,
        title=title,
        detail=detail,
        step_id=step_id,
        tool_execution_id=tool_execution_id,
        fields_json=json.dumps(fields or [], ensure_ascii=False),
        citations_json=json.dumps(citations or [], ensure_ascii=False),
    )
    session.add(event)
    return event


def record_memory_maintenance(
    run_id: str,
    *,
    expected_attempt_revision: int,
    result: MemoryMaintenanceResult | None = None,
    error: Exception | None = None,
) -> None:
    usage = result.usage if result else getattr(error, "usage", {})
    with SessionLocal() as session:
        claimed = session.execute(
            update(ConversationRun)
            .where(
                ConversationRun.id == run_id,
                ConversationRun.attempt_revision == expected_attempt_revision,
            )
            .values(attempt_revision=ConversationRun.attempt_revision)
        )
        if claimed.rowcount != 1:
            session.rollback()
            return
        run = session.get(ConversationRun, run_id)
        if usage:
            add_model_usage(run, usage)
        if error:
            add_event(
                session,
                run.id,
                "memory",
                "对话记忆维护失败",
                status="failed",
                detail=str(error),
            )
        elif result and result.status != "not_needed":
            title = "对话记忆已压缩" if result.status == "compacted" else "对话记忆已刷新"
            add_event(session, run.id, "memory", title)
        session.commit()


def delete_conversation_runs(session, conversation_ids: list[str]) -> None:
    run_ids = list(
        session.scalars(
            select(ConversationRun.id).where(
                ConversationRun.conversation_id.in_(conversation_ids)
            )
        )
    )
    if not run_ids:
        return
    delete_run_artifacts(run_ids)
    session.execute(delete(RunEvent).where(RunEvent.run_id.in_(run_ids)))
    session.execute(delete(ToolExecution).where(ToolExecution.run_id.in_(run_ids)))
    session.execute(delete(ToolApproval).where(ToolApproval.run_id.in_(run_ids)))
    session.execute(delete(ResearchStep).where(ResearchStep.run_id.in_(run_ids)))
    session.execute(delete(ConversationRun).where(ConversationRun.id.in_(run_ids)))


def tool_observer(run_id: str, registry, step_id: str | None = None):
    executions: dict[str, tuple[str, float]] = {}

    def counts_toward_budget(tool_name: str) -> bool:
        try:
            return registry.get(tool_name).budget_cost > 0
        except ValueError:
            return True

    async def observe(activity: ToolActivity) -> None:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            if not run or run.status in {"canceling", "canceled", "failed"}:
                return
            execution_id, started = executions.get(activity.call_id, ("", time.perf_counter()))
            execution = session.get(ToolExecution, execution_id) if execution_id else None
            if activity.phase == "started":
                display_name = activity.tool_name
                try:
                    spec = registry.get(activity.tool_name)
                    display_name = spec.display_name
                    params = spec.validate(activity.arguments)
                    fields = _field_dicts(spec.format_parameters(params))
                except ValueError:
                    fields = []
                execution = ToolExecution(
                    run_id=run_id,
                    step_id=step_id,
                    call_id=(
                        f"{step_id}:{activity.call_id}" if step_id else activity.call_id
                    ),
                    tool_name=activity.tool_name,
                    arguments_json=json.dumps(fields, ensure_ascii=False),
                )
                session.add(execution)
                session.flush()
                executions[activity.call_id] = (execution.id, started)
                run.current_activity = f"正在{display_name}"
                if step_id:
                    session.execute(
                        update(ResearchStep)
                        .where(ResearchStep.id == step_id)
                        .values(current_activity=f"正在{display_name}")
                    )
                add_event(
                    session,
                    run_id,
                    "tool_started",
                    display_name,
                    status="running",
                    step_id=step_id,
                    tool_execution_id=execution.id,
                    fields=fields,
                )
            elif activity.phase == "finished" and activity.invoked:
                if not execution:
                    return
                elapsed = int((time.perf_counter() - started) * 1000)
                fields = _field_dicts(activity.invoked.result.fields)
                if activity.cached:
                    fields.insert(0, {"label": "缓存", "value": "运行内命中"})
                execution.status = "succeeded"
                persisted = {
                    "display_name": activity.invoked.display_name,
                    "summary": activity.invoked.result.summary,
                    "fields": fields,
                    "cache_hit": activity.cached,
                    "artifact_path": activity.invoked.result.artifact_path,
                }
                if not activity.invoked.result.artifact_path:
                    persisted["data"] = activity.invoked.result.data
                execution.result_json = json.dumps(persisted, ensure_ascii=False)
                execution.citations_json = json.dumps(
                    activity.invoked.result.citations, ensure_ascii=False
                )
                execution.elapsed_ms = elapsed
                execution.finished_at = utcnow()
                run.current_activity = activity.invoked.result.summary
                if counts_toward_budget(activity.tool_name) and not activity.cached:
                    session.execute(
                        update(ConversationRun)
                        .where(ConversationRun.id == run_id)
                        .values(tool_calls_used=ConversationRun.tool_calls_used + 1)
                    )
                    if step_id:
                        session.execute(
                            update(ResearchStep)
                            .where(ResearchStep.id == step_id)
                            .values(tool_calls_used=ResearchStep.tool_calls_used + 1)
                        )
                add_event(
                    session,
                    run_id,
                    "tool_finished",
                    activity.invoked.display_name,
                    detail=(
                        f"{activity.invoked.result.summary}（缓存命中）"
                        if activity.cached
                        else activity.invoked.result.summary
                    ),
                    step_id=step_id,
                    tool_execution_id=execution.id,
                    fields=fields,
                    citations=activity.invoked.result.citations,
                )
            elif activity.phase == "failed":
                try:
                    display_name = registry.get(activity.tool_name).display_name
                except ValueError:
                    display_name = activity.tool_name
                if not execution:
                    execution = ToolExecution(
                        run_id=run_id,
                        step_id=step_id,
                        call_id=(
                            f"{step_id}:{activity.call_id}" if step_id else activity.call_id
                        ),
                        tool_name=activity.tool_name,
                        arguments_json="[]",
                    )
                    session.add(execution)
                    session.flush()
                execution.status = "failed"
                execution.error = activity.error
                execution.elapsed_ms = int((time.perf_counter() - started) * 1000)
                execution.finished_at = utcnow()
                if counts_toward_budget(activity.tool_name):
                    session.execute(
                        update(ConversationRun)
                        .where(ConversationRun.id == run_id)
                        .values(tool_calls_used=ConversationRun.tool_calls_used + 1)
                    )
                    if step_id:
                        session.execute(
                            update(ResearchStep)
                            .where(ResearchStep.id == step_id)
                            .values(tool_calls_used=ResearchStep.tool_calls_used + 1)
                        )
                add_event(
                    session,
                    run_id,
                    "tool_finished",
                    display_name,
                    status="failed",
                    detail=activity.error,
                    step_id=step_id,
                    tool_execution_id=execution.id,
                )
            session.commit()

    return observe


def _finish_chat_cancellation(session, run: ConversationRun, assistant: Message) -> None:
    run.status = "canceled"
    run.stage = "canceled"
    run.current_activity = "已取消"
    run.finished_at = utcnow()
    run.tool_checkpoint_json = "{}"
    assistant.status = "canceled"
    session.execute(
        update(ToolApproval)
        .where(ToolApproval.run_id == run.id, ToolApproval.status == "pending")
        .values(status="canceled", decided_at=utcnow())
    )
    add_event(session, run.id, "done", "运行已取消", status="canceled")


async def process_chat_run(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status != "queued":
            return
        conversation = session.get(Conversation, run.conversation_id)
        user_message = session.get(Message, run.user_message_id)
        assistant = session.get(Message, run.assistant_message_id)
        profile = session.get(ModelProfile, run.model_profile_id)
        if (
            not conversation
            or not user_message
            or not assistant
            or not profile
            or profile.kind != "chat"
            or not profile.is_enabled
        ):
            raise RuntimeError("聊天运行缺少必要数据")
        conversation_id = conversation.id
        scope = RunScopeSnapshot.model_validate_json(run.scope_json)
        workspace = validate_persisted_scope(
            session,
            conversation.project_id,
            scope,
            run.workspace_root,
        )
        knowledge_scopes = knowledge_tool_scopes(scope, profile.id)
        thinking_effort = run.thinking_effort
        tool_session = prepare_chat_tool_session(
            session,
            run=run,
            conversation=conversation,
            knowledge_scopes=knowledge_scopes,
            profile=profile,
            user_message=user_message,
            workspace=workspace,
            knowledge_required=scope.knowledge_explicit,
            workspace_paths=tuple(scope.workspace_paths),
        )
        registry = tool_session.registry
        approvals = list(
            session.scalars(select(ToolApproval).where(ToolApproval.run_id == run.id))
        )
        approved_rules = frozenset(
            item.rule_key for item in approvals if item.status == "approved"
        )
        rejected_call_ids = frozenset(
            item.call_id for item in approvals if item.status == "rejected"
        )
        context = ToolContext(run.id)
        run.status = "running"
        run.stage = "chatting"
        run.started_at = run.started_at or utcnow()
        run.current_activity = (
            "模型正在判断是否需要工具"
            if registry.names
            else "模型正在回答"
        )
        assistant.status = "running"
        add_event(
            session,
            run.id,
            "stage",
            "审批后继续执行" if tool_session.resumed else "开始智能聊天",
            status="running",
        )
        session.commit()

    client = ModelClient(profile)
    runtime = ToolRuntime(
        registry,
        artifact_writer=artifact_writer(get_settings().chat_tool_result_max_tokens),
        policy=CommandToolPolicy(workspace),
    )
    loop = await run_tool_loop(
        client,
        tool_session.state,
        runtime,
        context,
        max_rounds=tool_session.max_rounds,
        max_tool_calls=tool_session.max_tool_calls,
        max_output_tokens=tool_session.max_output_tokens,
        max_tool_result_tokens=tool_session.max_tool_result_tokens,
        max_context_tokens=tool_session.max_context_tokens,
        thinking_effort=thinking_effort,
        observer=tool_observer(run_id, registry),
        tool_policy=tool_session.tool_policy,
        required_first_tool_names=tool_session.required_first_tool_names,
        approved_rules=approved_rules,
        rejected_call_ids=rejected_call_ids,
    )
    if loop.stop_reason == "approval_required":
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            assistant = session.get(Message, run.assistant_message_id) if run else None
            if not run or not assistant:
                return
            if run.status == "canceling":
                _finish_chat_cancellation(session, run, assistant)
                session.commit()
                return
            if run.status == "canceled":
                return
            existing = set(
                session.scalars(
                    select(ToolApproval.call_id).where(ToolApproval.run_id == run.id)
                )
            )
            for item in loop.state.pending_approvals:
                if item["call_id"] in existing:
                    continue
                session.add(
                    ToolApproval(
                        run_id=run.id,
                        call_id=item["call_id"],
                        tool_name=item["tool_name"],
                        rule_key=item["rule_key"],
                        reason=item["reason"],
                        risk_types_json=json.dumps(item["risk_types"], ensure_ascii=False),
                        targets_json=json.dumps(item["targets"], ensure_ascii=False),
                        details_json=json.dumps(item["details"], ensure_ascii=False),
                    )
                )
            run.status = "awaiting_approval"
            run.stage = "awaiting_approval"
            run.current_activity = "等待用户批准命令"
            run.tool_checkpoint_json = tool_session.checkpoint_json(loop.state)
            run.tool_current_tokens = loop.tool_current_tokens
            _set_loop_usage(run, loop.state)
            assistant.status = "running"
            add_event(
                session,
                run.id,
                "awaiting_approval",
                "命令正在等待批准",
                status="running",
                detail="批准或拒绝后将从当前工具批次继续，不会重新请求模型。",
            )
            session.commit()
        return
    if loop.stop_reason not in {"completed", "terminal_tool"}:
        loop = await finalize_chat_answer(client, loop, tool_session.max_output_tokens)
    answer, citations = used_citations(loop.content, loop.citations)
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id) if run else None
        if not run or not assistant:
            return
        if run.status == "canceling":
            _finish_chat_cancellation(session, run, assistant)
            session.commit()
            return
        if run.status == "canceled":
            return
        run.status = "succeeded"
        run.stage = "done"
        run.current_activity = "回答完成"
        _set_loop_usage(run, loop.state)
        run.tool_calls_used = max(run.tool_calls_used, loop.tool_calls_used)
        run.tool_current_tokens = loop.tool_current_tokens
        run.tool_checkpoint_json = "{}"
        run.finished_at = utcnow()
        assistant.content = answer
        assistant.citations_json = json.dumps(citations, ensure_ascii=False)
        assistant.status = "succeeded"
        assistant.error = None
        add_event(session, run.id, "answer", "回答已生成")
        add_event(session, run.id, "done", "智能聊天完成")
        memory_attempt_revision = run.attempt_revision
        session.commit()

    try:
        memory_result = await maintain_conversation_memory(conversation_id, profile)
    except Exception as exc:
        logger.exception("Conversation memory maintenance failed")
        record_memory_maintenance(
            run_id,
            expected_attempt_revision=memory_attempt_revision,
            error=exc,
        )
    else:
        record_memory_maintenance(
            run_id,
            expected_attempt_revision=memory_attempt_revision,
            result=memory_result,
        )
