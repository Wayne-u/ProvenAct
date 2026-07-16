from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from .models import Project


def claim_project_write(session: Session, project_id: str) -> Project | None:
    claimed = session.execute(
        update(Project)
        .where(Project.id == project_id)
        .values(updated_at=Project.updated_at)
    )
    if claimed.rowcount != 1:
        return None
    return session.get(Project, project_id)
