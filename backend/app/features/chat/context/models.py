from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.persistence.database import Base
from app.persistence.models import uid, utcnow
from app.features.chat.context.state import EMPTY_CONTEXT_STATE


class ConversationBranch(Base):
    __tablename__ = "conversation_branches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    parent_branch_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversation_branches.id", ondelete="SET NULL"), index=True
    )
    forked_from_checkpoint_id: Mapped[str | None] = mapped_column(String(36), index=True)
    head_run_id: Mapped[str | None] = mapped_column(String(36), index=True)
    current_generation_id: Mapped[str | None] = mapped_column(String(36), index=True)
    label: Mapped[str] = mapped_column(String(120), default="main")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContextGeneration(Base):
    __tablename__ = "context_generations"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id", "branch_id", "generation", name="uq_context_generation"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    branch_id: Mapped[str] = mapped_column(
        ForeignKey("conversation_branches.id", ondelete="CASCADE"), index=True
    )
    generation: Mapped[int] = mapped_column(Integer)
    parent_generation_id: Mapped[str | None] = mapped_column(
        ForeignKey("context_generations.id", ondelete="SET NULL"), index=True
    )
    source_run_id: Mapped[str | None] = mapped_column(String(36), index=True)
    source_group_seq: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(String(32), default="initial")
    created_seq: Mapped[int] = mapped_column(Integer, default=0)
    compacted_through_seq: Mapped[int | None] = mapped_column(Integer)
    current_state_json: Mapped[str] = mapped_column(Text, default=EMPTY_CONTEXT_STATE)
    rollup_json: Mapped[str] = mapped_column(Text, default="[]")
    active_fact_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    segment_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    anchor_message_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    raw_tail_message_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    history_projection_json: Mapped[str] = mapped_column(
        Text,
        default='{"version":1,"turns":[]}',
        server_default='{"version":1,"turns":[]}',
    )
    stable_prefix_hash: Mapped[str] = mapped_column(String(64), default="")
    rules_hash: Mapped[str] = mapped_column(String(64), default="")
    tool_schema_hash: Mapped[str] = mapped_column(String(64), default="")
    model_profile_id: Mapped[str | None] = mapped_column(String(36), index=True)
    before_tokens: Mapped[int] = mapped_column(Integer, default=0)
    after_tokens: Mapped[int] = mapped_column(Integer, default=0)
    trigger_tokens: Mapped[int] = mapped_column(Integer, default=0)
    target_tokens: Mapped[int] = mapped_column(Integer, default=0)
    target_ratio: Mapped[int] = mapped_column(Integer, default=35)
    actual_ratio: Mapped[int] = mapped_column(Integer, default=0)
    protected_floor: Mapped[int] = mapped_column(Integer, default=4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContextSegment(Base):
    __tablename__ = "context_segments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    branch_id: Mapped[str] = mapped_column(
        ForeignKey("conversation_branches.id", ondelete="CASCADE"), index=True
    )
    generation_id: Mapped[str] = mapped_column(
        ForeignKey("context_generations.id", ondelete="CASCADE"), index=True
    )
    start_seq: Mapped[int] = mapped_column(Integer)
    end_seq: Mapped[int] = mapped_column(Integer)
    source_run_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    summary_json: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContextFact(Base):
    __tablename__ = "context_facts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(32), index=True)
    text: Mapped[str] = mapped_column(Text)
    rationale: Mapped[str] = mapped_column(Text, default="")
    source_message_id: Mapped[str | None] = mapped_column(String(36), index=True)
    source_run_id: Mapped[str | None] = mapped_column(String(36), index=True)
    evidence_artifact_id: Mapped[str | None] = mapped_column(String(36), index=True)
    supersedes_fact_id: Mapped[str | None] = mapped_column(
        ForeignKey("context_facts.id", ondelete="SET NULL"), index=True
    )
    created_generation_id: Mapped[str] = mapped_column(
        ForeignKey("context_generations.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContextArtifact(Base):
    __tablename__ = "context_artifacts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    run_id: Mapped[str | None] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    storage_key: Mapped[str] = mapped_column(String(160), unique=True)
    sha256: Mapped[str] = mapped_column(String(64))
    byte_count: Mapped[int] = mapped_column(Integer)
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    media_type: Mapped[str] = mapped_column(String(120), default="application/json")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RunCheckpoint(Base):
    __tablename__ = "run_checkpoints"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    run_id: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    branch_id: Mapped[str] = mapped_column(String(36), index=True)
    generation_id: Mapped[str] = mapped_column(String(36), index=True)
    active_head_run_id: Mapped[str | None] = mapped_column(String(36), index=True)
    message_seq: Mapped[int] = mapped_column(Integer)
    model_profile_id: Mapped[str] = mapped_column(String(36))
    thinking_effort: Mapped[str] = mapped_column(String(16))
    permission_mode: Mapped[str] = mapped_column(String(24), default="auto")
    scope_json: Mapped[str] = mapped_column(Text)
    workspace_root: Mapped[str] = mapped_column(Text)
    workspace_tree_id: Mapped[str] = mapped_column(String(64), default="")
    workspace_digest: Mapped[str] = mapped_column(String(64), default="")
    git_head: Mapped[str] = mapped_column(String(64), default="")
    changed_paths_json: Mapped[str] = mapped_column(Text, default="[]")
    context_digest: Mapped[str] = mapped_column(String(64), default="")
    context_revision: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ModelCallUsage(Base):
    __tablename__ = "model_call_usage"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    generation_id: Mapped[str] = mapped_column(String(36), index=True)
    call_index: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(200))
    purpose: Mapped[str] = mapped_column(String(32), default="tool_decision")
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cached_input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    prefix_hash: Mapped[str] = mapped_column(String(64), default="")
    cold_start_reason: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


Index(
    "uq_model_call_usage_run_index",
    ModelCallUsage.run_id,
    ModelCallUsage.call_index,
    unique=True,
)
