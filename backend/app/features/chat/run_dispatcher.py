from __future__ import annotations

from sqlalchemy import update

from ...persistence.database import SessionLocal
from ...persistence.models import Conversation, KnowledgeBase, Message, ModelProfile, utcnow
from .capabilities import require_deep_research
from .models import ConversationRun, ResearchStep, ToolApproval, ToolExecution
from .service import add_event, process_chat_run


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
    except Exception as exc:
        _fail_run(run_id, exc)


def _fail_run(run_id: str, error: Exception) -> None:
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
            run.tool_checkpoint_json = "{}"
            session.execute(
                update(ToolApproval)
                .where(ToolApproval.run_id == run.id, ToolApproval.status == "pending")
                .values(status="canceled", decided_at=utcnow())
            )
            if assistant:
                assistant.status = "canceled"
            add_event(session, run.id, "done", "运行已取消", status="canceled")
            session.commit()
            return
        run.status = "failed"
        run.stage = "failed"
        run.current_activity = "运行失败"
        run.error = str(error)
        run.finished_at = utcnow()
        run.tool_checkpoint_json = "{}"
        session.execute(
            update(ToolApproval)
            .where(ToolApproval.run_id == run.id, ToolApproval.status == "pending")
            .values(status="canceled", decided_at=utcnow())
        )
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
                    error=str(error),
                    finished_at=utcnow(),
                )
            )
            session.execute(
                update(ToolExecution)
                .where(
                    ToolExecution.run_id == run.id,
                    ToolExecution.status == "running",
                )
                .values(status="failed", error=str(error), finished_at=utcnow())
            )
        if assistant:
            assistant.status = "failed"
            assistant.error = str(error)
        add_event(
            session,
            run.id,
            "error",
            "运行失败",
            status="failed",
            detail=str(error),
        )
        session.commit()
