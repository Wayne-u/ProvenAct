from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.persistence.database import Base
from app.persistence.models import TimestampMixin, uid, utcnow


class ConversationFollowUp(Base, TimestampMixin):
    __tablename__ = "conversation_followups"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id", "queue_position", name="uq_followup_conversation_position"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    branch_id: Mapped[str] = mapped_column(String(36), index=True)
    generation_id: Mapped[str] = mapped_column(String(36), index=True)
    queue_position: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(String(16), default="queue", index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    content: Mapped[str] = mapped_column(Text, default="")
    composer_text: Mapped[str] = mapped_column(Text, default="")
    mentions_json: Mapped[str] = mapped_column(Text, default="[]")
    references_json: Mapped[str] = mapped_column(Text, default="[]")
    model_profile_id: Mapped[str] = mapped_column(ForeignKey("model_profiles.id"))
    thinking_effort: Mapped[str] = mapped_column(String(16), default="off")
    permission_mode: Mapped[str] = mapped_column(String(24), default="auto")
    agent_mode: Mapped[str] = mapped_column(String(16), default="default")
    requested_skill: Mapped[str | None] = mapped_column(String(64))
    skill_arguments: Mapped[str] = mapped_column(Text, default="")
    target_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversation_runs.id", ondelete="SET NULL"), index=True
    )
    target_generation_id: Mapped[str | None] = mapped_column(String(36), index=True)
    promoted_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversation_runs.id", ondelete="SET NULL"), index=True
    )
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


Index(
    "ix_followup_queue_order",
    ConversationFollowUp.conversation_id,
    ConversationFollowUp.mode,
    ConversationFollowUp.status,
    ConversationFollowUp.queue_position,
)


class FollowUpAttachment(Base):
    __tablename__ = "followup_attachments"
    __table_args__ = (
        UniqueConstraint("followup_id", "ordinal", name="uq_followup_attachment_ordinal"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    followup_id: Mapped[str] = mapped_column(
        ForeignKey("conversation_followups.id", ondelete="CASCADE"), index=True
    )
    ordinal: Mapped[int] = mapped_column(Integer)
    display_name: Mapped[str] = mapped_column(String(255))
    mime_type: Mapped[str] = mapped_column(String(160), default="application/octet-stream")
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    storage_key: Mapped[str] = mapped_column(String(64), index=True)
    is_image: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
