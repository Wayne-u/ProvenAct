from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.ingestion.chunking import token_count
from app.persistence.database import Base
from app.persistence.models import utcnow

from .models import SkillRecord


class SkillContentBlob(Base):
    __tablename__ = "skill_content_blobs"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    content: Mapped[str] = mapped_column(Text)
    byte_size: Mapped[int] = mapped_column(Integer)
    token_count: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def store_skill_content(session: Session, record: SkillRecord) -> int:
    if record.content is None:
        raise ValueError(f"Skill {record.name} 没有可快照的正文")
    payload = record.content.encode("utf-8")
    existing = session.get(SkillContentBlob, record.sha256)
    if existing:
        if existing.content != record.content:
            raise RuntimeError("Skill SHA 对应的正文内容冲突")
        return existing.token_count
    tokens = token_count(record.content)
    session.add(
        SkillContentBlob(
            sha256=record.sha256,
            content=record.content,
            byte_size=len(payload),
            token_count=tokens,
        )
    )
    return tokens


def load_skill_content(session: Session, sha256: str) -> str:
    blob = session.get(SkillContentBlob, sha256)
    if not blob:
        raise RuntimeError("Skill 正文快照不存在")
    return blob.content
