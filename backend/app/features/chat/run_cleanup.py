from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ...runtime.tool_artifacts import delete_run_artifacts
from .models import (
    ConversationRun,
    ResearchStep,
    RunEvent,
    ToolApproval,
    ToolExecution,
    WorkspacePatch,
)


def delete_conversation_runs(session: Session, conversation_ids: list[str]) -> None:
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
    session.execute(delete(WorkspacePatch).where(WorkspacePatch.run_id.in_(run_ids)))
    session.execute(delete(ToolExecution).where(ToolExecution.run_id.in_(run_ids)))
    session.execute(delete(ToolApproval).where(ToolApproval.run_id.in_(run_ids)))
    session.execute(delete(ResearchStep).where(ResearchStep.run_id.in_(run_ids)))
    session.execute(delete(ConversationRun).where(ConversationRun.id.in_(run_ids)))
