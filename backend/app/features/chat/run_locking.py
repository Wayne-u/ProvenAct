from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ...persistence.models import Conversation
from ..projects.models import Project
from .models import ConversationRun


def claim_run_project_write(session: Session, run_id: str) -> bool:
    project_ids = (
        select(Conversation.project_id)
        .join(ConversationRun, ConversationRun.conversation_id == Conversation.id)
        .where(ConversationRun.id == run_id)
    )
    claimed = session.execute(
        update(Project)
        .where(Project.id.in_(project_ids), Project.archived_at.is_(None))
        .values(updated_at=Project.updated_at)
    )
    return claimed.rowcount == 1
