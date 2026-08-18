from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.persistence.database import SessionLocal
from app.persistence.models import Message, utcnow
from app.runtime.internal_protocol import contains_internal_tool_protocol
from app.runtime.tools.artifacts import artifact_metadata
from app.runtime.tools.audit import tool_execution_id
from app.runtime.tools.contracts import DisplayField, ToolRegistry
from app.runtime.tools.state import AssistantStreamUpdate, ToolActivity
from app.features.chat.context.models import ContextArtifact
from app.features.chat.runs.models import ConversationRun, RunEvent, ToolExecution
from app.features.chat.runs.locking import claim_run_project_write
from app.features.chat.runs.audit import tool_argument_audit_json
from app.features.tasks.tool_sync import sync_terminal_shell_call


_DISPLAY_VALUE_MAX = 2_000
_ERROR_MAX = 1_000


def _cap_display(value: str | list[str], limit: int = _DISPLAY_VALUE_MAX) -> str | list[str]:
    if isinstance(value, list):
        return [_cap_display(item, limit) for item in value]
    return value if len(value) <= limit else f"{value[:limit]} …"


def _field_dicts(fields: list[DisplayField]) -> list[dict[str, Any]]:
    return [{"label": item.label, "value": _cap_display(item.value)} for item in fields]


_SENSITIVE_LABEL = re.compile(r"(?i)(?:api.?key|token|password|passwd|secret|credential)")
_SENSITIVE_VALUE = re.compile(
    r"(?i)((?:--?(?:api[-_]?key|access[-_]?token|auth[-_]?token|password|passwd|secret|credential)"
    r"|\$env:[A-Z0-9_]*(?:KEY|TOKEN|PASSWORD|SECRET|CREDENTIAL)[A-Z0-9_]*)\s*(?:=|\s)\s*)"
    r"(?:\"[^\"]*\"|'[^']*'|\S+)"
)


def _redact_value(value: str | list[str]) -> str | list[str]:
    if isinstance(value, list):
        return [_SENSITIVE_VALUE.sub(r"\1***", item) for item in value]
    return _SENSITIVE_VALUE.sub(r"\1***", value)


def _redact_arguments(value: Any, key: str = "") -> Any:
    if key and _SENSITIVE_LABEL.search(key):
        return "***"
    if isinstance(value, dict):
        return {
            str(item_key): _redact_arguments(item, str(item_key))
            for item_key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_arguments(item) for item in value]
    if isinstance(value, str):
        return _redact_value(value)
    return value


def _audit_fields(
    registry: ToolRegistry,
    tool_name: str,
    arguments: dict[str, Any],
) -> tuple[str, str, list[dict[str, Any]]]:
    display_name = tool_name
    effect = "mutating"
    try:
        spec = registry.get(tool_name)
        display_name = spec.display_name
        effect = spec.declared_effect
        params = spec.validate(arguments)
        fields = spec.format_parameters(params)
    except ValueError:
        fields = [DisplayField(str(key), str(value)[:2_000]) for key, value in arguments.items()]
    return (
        display_name,
        effect,
        [
            {
                "label": item.label,
                "value": "***"
                if _SENSITIVE_LABEL.search(item.label)
                else _redact_value(item.value),
            }
            for item in fields
        ],
    )


def add_event(
    session: Session,
    run_id: str,
    event_type: str,
    title: str,
    *,
    status: str = "succeeded",
    detail: str = "",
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
        tool_execution_id=tool_execution_id,
        fields_json=json.dumps(fields or [], ensure_ascii=False),
        citations_json=json.dumps(citations or [], ensure_ascii=False),
    )
    session.add(event)
    return event


_NARRATIVE_MAX_CHARS = 4_000
_NARRATIVE_SUCCESS_INTERVAL = 10
_STREAM_FLUSH_SECONDS = 0.04
_stream_waiters: dict[str, set[asyncio.Event]] = {}


def subscribe_run_stream(run_id: str) -> asyncio.Event:
    signal = asyncio.Event()
    _stream_waiters.setdefault(run_id, set()).add(signal)
    return signal


def unsubscribe_run_stream(run_id: str, signal: asyncio.Event) -> None:
    waiters = _stream_waiters.get(run_id)
    if not waiters:
        return
    waiters.discard(signal)
    if not waiters:
        _stream_waiters.pop(run_id, None)


def notify_run_stream(run_id: str) -> None:
    for signal in tuple(_stream_waiters.get(run_id, ())):
        signal.set()


def assistant_stream_observer(run_id: str):
    latest = ""
    latest_disposition = "streaming"
    persisted = ""
    last_flush = 0.0
    flush_task: asyncio.Task[None] | None = None
    flush_error: Exception | None = None

    def write_snapshot(text: str, event_type: str, status: str) -> None:
        nonlocal persisted, last_flush
        with SessionLocal() as session:
            if not claim_run_project_write(session, run_id):
                return
            run = session.get(ConversationRun, run_id)
            assistant = session.get(Message, run.assistant_message_id) if run else None
            if not run or not assistant or run.status in {"canceled", "failed"}:
                return
            if event_type == "assistant_stream_started" or status in {
                "streaming",
                "continued",
            }:
                assistant.content = ""
            else:
                assistant.content = text
            add_event(
                session,
                run_id,
                event_type,
                "正在生成回答" if event_type != "assistant_stream_finished" else "回答片段生成结束",
                status=status,
                detail=text,
            )
            session.commit()
            notify_run_stream(run_id)
            persisted = text
            last_flush = time.perf_counter()

    async def flush_pending(delay: float) -> None:
        nonlocal flush_task, flush_error
        current = asyncio.current_task()
        try:
            await asyncio.sleep(delay)
            if latest != persisted:
                write_snapshot(latest, "assistant_stream_delta", latest_disposition)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            flush_error = exc
        finally:
            if flush_task is current:
                flush_task = None

    async def cancel_pending() -> None:
        nonlocal flush_task
        task = flush_task
        flush_task = None
        if not task:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def observe(update: AssistantStreamUpdate) -> None:
        nonlocal latest, latest_disposition, flush_error, flush_task
        if flush_error:
            error = flush_error
            flush_error = None
            raise error
        if update.phase == "started":
            await cancel_pending()
            latest = ""
            latest_disposition = update.disposition
            write_snapshot("", "assistant_stream_started", update.disposition)
            return
        if update.phase == "delta":
            if contains_internal_tool_protocol(update.text):
                return
            latest = update.text
            latest_disposition = update.disposition
            if latest == persisted or flush_task:
                return
            delay = _STREAM_FLUSH_SECONDS - (time.perf_counter() - last_flush)
            if delay <= 0:
                write_snapshot(latest, "assistant_stream_delta", latest_disposition)
            else:
                flush_task = asyncio.create_task(flush_pending(delay))
            return
        await cancel_pending()
        if update.text and contains_internal_tool_protocol(update.text):
            latest = ""
        elif update.text:
            latest = update.text
        write_snapshot(latest, "assistant_stream_finished", update.disposition)

    return observe


def narrative_observer(run_id: str):
    async def emit(text: str) -> None:
        narrative = text.strip()
        if not narrative or contains_internal_tool_protocol(narrative):
            return
        with SessionLocal() as session:
            if not claim_run_project_write(session, run_id):
                return
            run = session.get(ConversationRun, run_id)
            if not run or run.status in {"canceling", "canceled", "failed"}:
                return
            last_note_id = session.scalar(
                select(func.max(RunEvent.id)).where(
                    RunEvent.run_id == run_id,
                    RunEvent.event_type == "assistant_note",
                )
            ) or 0
            successful_tools = session.scalar(
                select(func.count())
                .select_from(RunEvent)
                .where(
                    RunEvent.run_id == run_id,
                    RunEvent.event_type == "tool_finished",
                    RunEvent.status == "succeeded",
                    RunEvent.id > last_note_id,
                )
            ) or 0
            forced_event = session.scalar(
                select(RunEvent.event_type)
                .where(
                    RunEvent.run_id == run_id,
                    RunEvent.event_type.in_(
                        {"runtime_task_delivered", "guidance_applied"}
                    ),
                    RunEvent.id > last_note_id,
                )
                .order_by(RunEvent.id.desc())
                .limit(1)
            )
            if successful_tools < _NARRATIVE_SUCCESS_INTERVAL and not forced_event:
                return
            add_event(
                session,
                run_id,
                "assistant_note",
                "",
                detail=narrative[:_NARRATIVE_MAX_CHARS],
            )
            session.commit()

    return emit


def tool_observer(
    run_id: str,
    registry: ToolRegistry,
):
    executions: dict[str, tuple[str, float]] = {}

    def counts_toward_budget(tool_name: str) -> bool:
        try:
            return registry.get(tool_name).budget_cost > 0
        except ValueError:
            return True

    async def observe(activity: ToolActivity) -> None:
        sync_shell = activity.phase == "finished" and activity.tool_name == "shell"
        with SessionLocal() as session:
            if not claim_run_project_write(session, run_id):
                return
            run = session.get(ConversationRun, run_id)
            if not run:
                return
            if activity.phase == "started" and run.status in {
                "canceling",
                "canceled",
                "failed",
            }:
                return
            stored_call_id = activity.call_id
            execution_id, started = executions.get(
                activity.call_id,
                ("", 0.0),
            )
            execution = (
                session.get(ToolExecution, execution_id)
                if execution_id
                else session.scalar(
                    select(ToolExecution).where(
                        ToolExecution.run_id == run_id,
                        ToolExecution.call_id == stored_call_id,
                    )
                )
            )
            display_name, effect, fields = _audit_fields(
                registry,
                activity.tool_name,
                activity.arguments,
            )
            if activity.phase == "planned":
                if execution:
                    raise RuntimeError(f"工具调用标识重复：{activity.call_id}")
                execution = ToolExecution(
                    id=tool_execution_id(run_id, stored_call_id),
                    run_id=run_id,
                    call_id=stored_call_id,
                    tool_name=activity.tool_name,
                    effect=effect,
                    side_effect_started=False,
                    arguments_json=tool_argument_audit_json(
                        _redact_arguments(activity.arguments),
                        fields,
                    ),
                    status="planned",
                )
                session.add(execution)
                session.flush()
                executions[activity.call_id] = (execution.id, 0.0)
            elif activity.phase == "started":
                if not execution:
                    raise RuntimeError(f"工具调用缺少计划审计：{activity.call_id}")
                started = time.perf_counter()
                executions[activity.call_id] = (execution.id, started)
                execution.status = "running"
                execution.side_effect_started = effect == "mutating"
                run.current_activity = f"正在{display_name}"
                add_event(
                    session,
                    run_id,
                    "tool_started",
                    display_name,
                    status="running",
                    tool_execution_id=execution.id,
                    fields=fields,
                )
            elif activity.phase == "progress":
                if not execution or not activity.progress_text:
                    return
                try:
                    display_name = registry.get(activity.tool_name).display_name
                except ValueError:
                    display_name = activity.tool_name
                add_event(
                    session,
                    run_id,
                    "tool_progress",
                    display_name,
                    status="running",
                    detail=activity.progress_text[-8_000:],
                    tool_execution_id=execution.id,
                    fields=[
                        {
                            "label": "输出通道",
                            "value": activity.progress_channel,
                        }
                    ],
                )
            elif activity.phase == "finished" and activity.invoked:
                if not execution:
                    return
                elapsed = int((time.perf_counter() - started) * 1000) if started else 0
                fields = _field_dicts(activity.invoked.result.fields)
                result_failed = activity.invoked.result.is_error
                execution.status = "error" if result_failed else "completed"
                execution.error = activity.invoked.result.summary if result_failed else None
                artifact_key = activity.invoked.result.artifact_path
                artifact_details: dict[str, Any] = {}
                if artifact_key:
                    artifact_media_type = (
                        activity.invoked.result.artifact_media_type
                        or (
                            "text/plain; charset=utf-8"
                            if artifact_key.endswith(".log")
                            else "application/json"
                        )
                    )
                    sha256, byte_count, artifact_tokens = artifact_metadata(
                        artifact_key,
                        artifact_media_type,
                    )
                    artifact_details = {
                        "artifact_path": artifact_key,
                        "sha256": sha256,
                        "byte_count": byte_count,
                        "token_count": artifact_tokens,
                        "media_type": artifact_media_type,
                    }
                persisted = {
                    "display_name": activity.invoked.display_name,
                    "summary": activity.invoked.result.summary,
                    "fields": fields,
                    "is_error": result_failed,
                    "artifact_path": artifact_key,
                    "artifact_media_type": artifact_details.get("media_type"),
                    "artifact_byte_count": artifact_details.get("byte_count"),
                    "data": (
                        artifact_details
                        if artifact_key.endswith(".json")
                        else activity.invoked.result.data
                    ),
                }
                execution.result_json = json.dumps(persisted, ensure_ascii=False)
                execution.citations_json = json.dumps(
                    activity.invoked.result.citations,
                    ensure_ascii=False,
                )
                execution.elapsed_ms = elapsed
                execution.finished_at = utcnow()
                if artifact_key and not session.scalar(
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
                            media_type=artifact_media_type,
                        )
                    )
                session.execute(
                    update(ConversationRun)
                    .where(
                        ConversationRun.id == run_id,
                        ConversationRun.status.not_in({"canceling", "canceled", "failed"}),
                    )
                    .values(current_activity=activity.invoked.result.summary)
                )
                if counts_toward_budget(activity.tool_name):
                    session.execute(
                        update(ConversationRun)
                        .where(ConversationRun.id == run_id)
                        .values(tool_calls_used=ConversationRun.tool_calls_used + 1)
                    )
                add_event(
                    session,
                    run_id,
                    "tool_finished",
                    activity.invoked.display_name,
                    status="failed" if result_failed else "succeeded",
                    detail=activity.invoked.result.summary,
                    tool_execution_id=execution.id,
                    fields=fields,
                    citations=activity.invoked.result.citations,
                )
            elif activity.phase == "deferred":
                if not execution:
                    raise RuntimeError(f"延后工具调用缺少计划审计：{activity.call_id}")
                execution.status = "deferred"
                execution.result_json = json.dumps(
                    {
                        "display_name": display_name,
                        "summary": activity.error,
                        "fields": fields,
                        "is_error": False,
                        "data": {
                            "status": "deferred",
                            "code": activity.error_code,
                        },
                    },
                    ensure_ascii=False,
                )
                execution.finished_at = utcnow()
                add_event(
                    session,
                    run_id,
                    "tool_finished",
                    display_name,
                    detail=activity.error,
                    tool_execution_id=execution.id,
                    fields=fields,
                )
            elif activity.phase == "failed":
                if not execution:
                    raise RuntimeError(f"失败工具调用缺少计划审计：{activity.call_id}")
                execution.status = "error"
                execution.error = _cap_display(activity.error or "", _ERROR_MAX) or None
                execution.error_code = activity.error_code
                execution.elapsed_ms = int((time.perf_counter() - started) * 1000) if started else 0
                execution.finished_at = utcnow()
                if activity.counts_toward_budget and counts_toward_budget(activity.tool_name):
                    session.execute(
                        update(ConversationRun)
                        .where(ConversationRun.id == run_id)
                        .values(tool_calls_used=ConversationRun.tool_calls_used + 1)
                    )
                add_event(
                    session,
                    run_id,
                    "tool_finished",
                    display_name,
                    status="failed",
                    detail=_cap_display(activity.error or "", _ERROR_MAX),
                    tool_execution_id=execution.id,
                )
            session.commit()
        if sync_shell:
            sync_terminal_shell_call(run_id, activity.call_id)

    return observe
