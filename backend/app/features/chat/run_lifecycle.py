from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from ...persistence.database import SessionLocal
from ...persistence.models import Message, utcnow
from .models import ConversationRun, ResearchStep, ToolApproval, ToolExecution
from .run_events import add_event


def mark_run_canceled(
    session: Session,
    run: ConversationRun,
    assistant: Message | None = None,
) -> None:
    if run.status == "canceled":
        return
    now = utcnow()
    run.status = "canceled"
    run.stage = "canceled"
    run.current_activity = "已取消"
    run.finished_at = now
    run.tool_checkpoint_json = "{}"
    session.execute(
        update(ToolApproval)
        .where(ToolApproval.run_id == run.id, ToolApproval.status == "pending")
        .values(status="canceled", decided_at=now)
    )
    session.execute(
        update(ToolExecution)
        .where(
            ToolExecution.run_id == run.id,
            ToolExecution.status.in_({"planned", "running"}),
        )
        .values(status="canceled", error="运行已取消", finished_at=now)
    )
    if run.mode == "deep_research":
        session.execute(
            update(ResearchStep)
            .where(
                ResearchStep.run_id == run.id,
                ResearchStep.status.in_({"running", "reviewing", "reviewing_active"}),
            )
            .values(status="canceled", current_activity="已取消", finished_at=now)
        )
    if assistant:
        assistant.status = "canceled"
        assistant.error = None
    add_event(session, run.id, "done", "运行已取消", status="canceled")


def finish_run_cancellation(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run:
            return
        assistant = session.get(Message, run.assistant_message_id)
        mark_run_canceled(session, run, assistant)
        session.commit()


def request_run_cancellation(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status in {"canceled", "succeeded", "failed"}:
            return
        run.status = "canceling"
        run.current_activity = "正在取消"
        session.commit()


def mark_run_failed(
    session: Session,
    run: ConversationRun,
    assistant: Message | None,
    detail: str,
) -> None:
    now = utcnow()
    run.status = "failed"
    run.stage = "failed"
    run.current_activity = "运行失败"
    run.error = detail
    run.finished_at = now
    run.tool_checkpoint_json = "{}"
    session.execute(
        update(ToolApproval)
        .where(ToolApproval.run_id == run.id, ToolApproval.status == "pending")
        .values(status="canceled", decided_at=now)
    )
    session.execute(
        update(ToolExecution)
        .where(
            ToolExecution.run_id == run.id,
            ToolExecution.status.in_({"planned", "running"}),
        )
        .values(status="error", error=detail, finished_at=now)
    )
    if run.mode == "deep_research":
        session.execute(
            update(ResearchStep)
            .where(
                ResearchStep.run_id == run.id,
                ResearchStep.status.in_({"running", "reviewing", "reviewing_active"}),
            )
            .values(
                status="failed",
                current_activity="运行失败",
                error=detail,
                finished_at=now,
            )
        )
    if assistant:
        assistant.status = "failed"
        assistant.error = detail
    add_event(session, run.id, "error", "运行失败", status="failed", detail=detail)


def fail_run(run_id: str, error: Exception) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id) if run else None
        if not run or run.status == "canceled":
            return
        if run.status == "canceling":
            mark_run_canceled(session, run, assistant)
        else:
            mark_run_failed(session, run, assistant, str(error))
        session.commit()
