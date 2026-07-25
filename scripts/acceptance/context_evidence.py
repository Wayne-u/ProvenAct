from __future__ import annotations


def compaction_evidence(conversation_id: str, input_limit: int) -> dict:
    from sqlalchemy import func, select

    from app.features.chat.context.models import ContextGeneration, ModelCallUsage
    from app.features.chat.runs.models import ConversationRun, RunEvent, ToolExecution
    from app.persistence.database import SessionLocal

    with SessionLocal() as session:
        generations = list(
            session.scalars(
                select(ContextGeneration)
                .where(ContextGeneration.conversation_id == conversation_id)
                .order_by(ContextGeneration.generation)
            )
        )
        run_ids = list(
            session.scalars(
                select(ConversationRun.id).where(
                    ConversationRun.conversation_id == conversation_id
                )
            )
        )
        events = list(
            session.scalars(select(RunEvent).where(RunEvent.run_id.in_(run_ids)))
        )
        usages = list(
            session.scalars(
                select(ModelCallUsage).where(
                    ModelCallUsage.conversation_id == conversation_id
                )
            )
        )
        tools = session.scalar(
            select(func.count(ToolExecution.id))
            .join(ConversationRun, ConversationRun.id == ToolExecution.run_id)
            .where(ConversationRun.conversation_id == conversation_id)
        )
    pressure = [item for item in generations if item.reason == "pressure"]
    return {
        "tool_compaction_events": sum(
            event.event_type == "context_compaction" for event in events
        ),
        "l2_calls": sum(item.purpose == "session_memory" for item in usages),
        "l3_generations": [
            {
                "id": item.id,
                "generation": item.generation,
                "before_tokens": item.before_tokens,
                "before_ratio_percent": round(
                    item.before_tokens / input_limit * 100, 2
                ),
                "after_tokens": item.after_tokens,
                "after_ratio_percent": item.actual_ratio,
            }
            for item in pressure
        ],
        "tool_execution_count": tools,
    }
