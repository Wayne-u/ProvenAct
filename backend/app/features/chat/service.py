from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from sqlalchemy import delete, select, update

from ...core.config import get_settings
from ...persistence.database import SessionLocal
from ...persistence.models import (
    Conversation,
    KnowledgeBase,
    Message,
    ModelProfile,
    utcnow,
)
from ...runtime.tool_artifacts import artifact_writer, delete_run_artifacts
from ...runtime.tool_contracts import DisplayField, ToolContext
from ...runtime.tool_loop import run_tool_loop
from ...runtime.tool_runtime import ToolRuntime
from ...runtime.tool_state import ToolActivity, ToolLoopState
from ...runtime.usage import add_model_usage, add_usage_totals
from ..models.client import ModelClient
from ..tools.workspace_tools import chat_workspace_tools
from .capabilities import require_deep_research
from .context_budget import prepare_chat_context
from .memory import MemoryMaintenanceResult, maintain_conversation_memory
from .models import ConversationRun, ResearchStep, RunEvent, ToolExecution
from .tool_finalizer import finalize_chat_answer

logger = logging.getLogger(__name__)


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
    result: MemoryMaintenanceResult | None = None,
    error: Exception | None = None,
) -> None:
    usage = result.usage if result else getattr(error, "usage", {})
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run:
            return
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
    session.execute(delete(ResearchStep).where(ResearchStep.run_id.in_(run_ids)))
    session.execute(delete(ConversationRun).where(ConversationRun.id.in_(run_ids)))


def _used_citations(
    answer: str, citations: list[dict[str, Any]]
) -> tuple[str, list[dict[str, Any]]]:
    by_id = {item.get("evidence_id"): item for item in citations if item.get("evidence_id")}
    order: list[str] = []
    for match in re.finditer(r"\[E(\d+)\]", answer):
        evidence_id = f"E{match.group(1)}"
        if evidence_id in by_id and evidence_id not in order:
            order.append(evidence_id)
    indexes = {evidence_id: index for index, evidence_id in enumerate(order, 1)}

    def replace(match: re.Match[str]) -> str:
        evidence_id = f"E{match.group(1)}"
        return f"[{indexes[evidence_id]}]" if evidence_id in indexes else ""

    rendered = re.sub(r"\[E(\d+)\]", replace, answer)
    selected = []
    for evidence_id in order:
        citation = dict(by_id[evidence_id])
        citation["index"] = indexes[evidence_id]
        selected.append(citation)
    return rendered.strip(), selected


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
                execution.result_json = json.dumps(
                    {
                        "display_name": activity.invoked.display_name,
                        "summary": activity.invoked.result.summary,
                        "fields": fields,
                        "cache_hit": activity.cached,
                        "artifact_path": activity.invoked.result.artifact_path,
                    },
                    ensure_ascii=False,
                )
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


async def process_chat_run(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status != "queued":
            return
        conversation = session.get(Conversation, run.conversation_id)
        user_message = session.get(Message, run.user_message_id)
        assistant = session.get(Message, run.assistant_message_id)
        profile = session.get(ModelProfile, run.model_profile_id)
        knowledge_base = (
            session.get(KnowledgeBase, conversation.knowledge_base_id)
            if conversation
            else None
        )
        if (
            not conversation
            or not user_message
            or not assistant
            or not profile
            or not knowledge_base
        ):
            raise RuntimeError("聊天运行缺少必要数据")
        conversation_id = conversation.id
        knowledge_base_id = conversation.knowledge_base_id
        folder_ids = json.loads(run.retrieval_folder_ids_json or "[]")
        run_mode = run.mode
        thinking_effort = run.thinking_effort
        profile_id = profile.id
        prepared = prepare_chat_context(
            session,
            knowledge_base=knowledge_base,
            conversation=conversation,
            profile=profile,
            current_content=user_message.content,
            current_message_id=user_message.id,
            thinking_effort=run.thinking_effort,
            folder_ids=folder_ids,
            extra_tools=tuple(chat_workspace_tools()) if run.code_tools_enabled else (),
        )
        registry = prepared.registry
        context = ToolContext(
            run_id=run.id,
            knowledge_base_id=knowledge_base_id,
            retrieval_folder_ids=folder_ids,
            model_profile_id=profile_id,
            mode=run_mode,
            workspace_root=run.workspace_root,
        )
        run.status = "running"
        run.stage = "chatting"
        run.started_at = run.started_at or utcnow()
        run.current_activity = (
            "模型正在判断是否需要工具"
            if prepared.capability.tools_enabled
            else "模型正在回答"
        )
        assistant.status = "running"
        add_event(session, run.id, "stage", "开始智能聊天", status="running")
        session.commit()

    client = ModelClient(profile)
    runtime = ToolRuntime(
        registry,
        artifact_writer=artifact_writer(get_settings().chat_tool_result_max_tokens),
    )
    loop = await run_tool_loop(
        client,
        ToolLoopState(prepared.messages),
        runtime,
        context,
        max_rounds=get_settings().chat_tool_max_rounds,
        max_tool_calls=get_settings().chat_tool_max_calls,
        max_output_tokens=prepared.limits.output_tokens,
        max_tool_result_tokens=prepared.limits.tool_hard_tokens,
        max_context_tokens=prepared.limits.input_tokens - prepared.tool_schema_tokens,
        thinking_effort=thinking_effort,
        observer=tool_observer(run_id, registry),
        tool_policy=prepared.capability.tool_policy,
    )
    if loop.stop_reason not in {"completed", "terminal_tool"}:
        loop = await finalize_chat_answer(client, loop, prepared.limits.output_tokens)
    answer, citations = _used_citations(loop.content, loop.citations)
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id) if run else None
        if not run or not assistant:
            return
        if run.status == "canceling":
            run.status = "canceled"
            run.stage = "canceled"
            run.current_activity = "已取消"
            run.finished_at = utcnow()
            assistant.status = "canceled"
            add_event(session, run.id, "done", "运行已取消", status="canceled")
            session.commit()
            return
        if run.status == "canceled":
            return
        run.status = "succeeded"
        run.stage = "done"
        run.current_activity = "回答完成"
        add_usage_totals(run, loop)
        run.tool_calls_used = max(run.tool_calls_used, loop.tool_calls_used)
        run.tool_current_tokens = loop.tool_current_tokens
        run.finished_at = utcnow()
        assistant.content = answer
        assistant.citations_json = json.dumps(citations, ensure_ascii=False)
        assistant.status = "succeeded"
        assistant.error = None
        add_event(session, run.id, "answer", "回答已生成")
        add_event(session, run.id, "done", "智能聊天完成")
        session.commit()

    try:
        memory_result = await maintain_conversation_memory(conversation_id, profile)
    except Exception as exc:
        logger.exception("Conversation memory maintenance failed")
        record_memory_maintenance(run_id, error=exc)
    else:
        record_memory_maintenance(run_id, result=memory_result)


async def process_conversation_run(run_id: str) -> None:
    try:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            profile = session.get(ModelProfile, run.model_profile_id) if run else None
            if run and (not profile or not profile.is_enabled):
                raise RuntimeError("运行使用的模型已禁用")
            mode = run.mode if run else None
        if mode == "chat":
            await process_chat_run(run_id)
        elif mode == "deep_research":
            with SessionLocal() as session:
                run = session.get(ConversationRun, run_id)
                conversation = (
                    session.get(Conversation, run.conversation_id) if run else None
                )
                knowledge_base = (
                    session.get(KnowledgeBase, conversation.knowledge_base_id)
                    if conversation
                    else None
                )
                if not knowledge_base:
                    raise RuntimeError("Deep Research 运行缺少知识库")
                await require_deep_research(session, knowledge_base)
            from ..research.scheduler import process_research_run

            await process_research_run(run_id)
        else:
            return
    except Exception as exc:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            assistant = session.get(Message, run.assistant_message_id) if run else None
            if not run or run.status == "canceled":
                return
            if run.status == "canceling":
                run.status = "canceled"
                run.stage = "canceled"
                run.current_activity = "已取消"
                run.finished_at = utcnow()
                if assistant:
                    assistant.status = "canceled"
                add_event(session, run.id, "done", "运行已取消", status="canceled")
                session.commit()
                return
            run.status = "failed"
            run.stage = "failed"
            run.current_activity = "运行失败"
            run.error = str(exc)
            run.finished_at = utcnow()
            if run.mode == "deep_research":
                session.execute(
                    update(ResearchStep)
                    .where(
                        ResearchStep.run_id == run.id,
                        ResearchStep.status.in_({"running", "reviewing_active"}),
                    )
                    .values(
                        status="failed",
                        current_activity="运行失败",
                        error=str(exc),
                        finished_at=utcnow(),
                    )
                )
                session.execute(
                    update(ToolExecution)
                    .where(
                        ToolExecution.run_id == run.id,
                        ToolExecution.status == "running",
                    )
                    .values(status="failed", error=str(exc), finished_at=utcnow())
                )
            if assistant:
                assistant.status = "failed"
                assistant.error = str(exc)
            add_event(
                session,
                run.id,
                "error",
                "运行失败",
                status="failed",
                detail=str(exc),
            )
            session.commit()
