from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.persistence.database import Base
from app.persistence.models import TimestampMixin, uid, utcnow
from app.features.chat.context.tail import EMPTY_CONTEXT_TAIL
from app.runtime.tools.contracts import AgentMode, TOOL_PROTOCOL_VERSION

ACTIVE_RUN_STATUSES = (
    "queued",
    "running",
    "canceling",
    "awaiting_approval",
)


class ConversationRun(Base, TimestampMixin):
    __tablename__ = "conversation_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    branch_id: Mapped[str] = mapped_column(String(36), index=True)
    generation_id: Mapped[str | None] = mapped_column(String(36), index=True)
    initial_generation_id: Mapped[str | None] = mapped_column(String(36), index=True)
    context_epoch: Mapped[int] = mapped_column(Integer, default=0)
    context_used_tokens: Mapped[int] = mapped_column(Integer, default=0)
    user_message_id: Mapped[str] = mapped_column(ForeignKey("messages.id"), unique=True)
    assistant_message_id: Mapped[str] = mapped_column(ForeignKey("messages.id"), unique=True)
    retry_of_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversation_runs.id", ondelete="SET NULL"), index=True
    )
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    stage: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    model_profile_id: Mapped[str] = mapped_column(ForeignKey("model_profiles.id"))
    thinking_effort: Mapped[str] = mapped_column(String(16), default="off")
    permission_mode: Mapped[str] = mapped_column(String(24), default="auto")
    agent_mode: Mapped[AgentMode] = mapped_column(String(16), default="default")
    scope_json: Mapped[str] = mapped_column(Text)
    workspace_root: Mapped[str] = mapped_column(Text)
    shell_policy_json: Mapped[str] = mapped_column(Text, default="")
    shell_policy_hash: Mapped[str] = mapped_column(String(64), default="")
    network_provider: Mapped[str] = mapped_column(String(24), default="")
    network_snapshot_json: Mapped[str] = mapped_column(Text, default="{}")
    network_policy_hash: Mapped[str] = mapped_column(String(64), default="")
    tool_schema_tokens: Mapped[int] = mapped_column(Integer, default=0)
    tool_schema_hash: Mapped[str] = mapped_column(String(64), default="")
    tool_protocol_version: Mapped[int] = mapped_column(
        Integer,
        default=TOOL_PROTOCOL_VERSION,
    )
    skill_catalog_json: Mapped[str] = mapped_column(Text, default='{"version":2,"skills":[]}')
    skill_catalog_tokens: Mapped[int] = mapped_column(Integer, default=0)
    active_skill_json: Mapped[str] = mapped_column(Text, default="{}")
    active_skill_tokens: Mapped[int] = mapped_column(Integer, default=0)
    max_tool_calls: Mapped[int] = mapped_column(Integer, default=8)
    tool_calls_used: Mapped[int] = mapped_column(Integer, default=0)
    current_activity: Mapped[str] = mapped_column(Text, default="等待执行")
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    reasoning_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cached_input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    model_calls: Mapped[int] = mapped_column(Integer, default=0)
    peak_input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    context_tail_json: Mapped[str] = mapped_column(Text, default=EMPTY_CONTEXT_TAIL)
    context_tail_tokens: Mapped[int] = mapped_column(Integer, default=0)
    tool_checkpoint_json: Mapped[str] = mapped_column(Text, default="{}")
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    code_validation_stale: Mapped[bool] = mapped_column(Boolean, default=False)


Index(
    "uq_active_conversation_run",
    ConversationRun.conversation_id,
    unique=True,
    sqlite_where=ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
)


class ToolApproval(Base):
    __tablename__ = "tool_approvals"
    __table_args__ = (UniqueConstraint("run_id", "call_id", name="uq_run_approval_call"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("conversation_runs.id"), index=True)
    call_id: Mapped[str] = mapped_column(String(160))
    tool_name: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    decision: Mapped[str] = mapped_column(String(24), default="")
    rule_key: Mapped[str] = mapped_column(String(64), index=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    risk_types_json: Mapped[str] = mapped_column(Text, default="[]")
    targets_json: Mapped[str] = mapped_column(Text, default="[]")
    details_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConversationPermissionGrant(Base):
    __tablename__ = "conversation_permission_grants"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id",
            "permission",
            "pattern",
            "policy_hash",
            name="uq_conversation_permission_grant",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    permission: Mapped[str] = mapped_column(String(64))
    pattern: Mapped[str] = mapped_column(Text)
    policy_hash: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ToolExecution(Base):
    __tablename__ = "tool_executions"
    __table_args__ = (UniqueConstraint("run_id", "call_id", name="uq_run_tool_call"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("conversation_runs.id"), index=True)
    call_id: Mapped[str] = mapped_column(String(160))
    tool_name: Mapped[str] = mapped_column(String(64))
    effect: Mapped[str] = mapped_column(String(24), default="mutating")
    side_effect_started: Mapped[bool] = mapped_column(Boolean, default=False)
    arguments_json: Mapped[str] = mapped_column(Text, default="{}")
    result_json: Mapped[str] = mapped_column(Text, default="{}")
    citations_json: Mapped[str] = mapped_column(Text, default="[]")
    status: Mapped[str] = mapped_column(String(24), default="planned", index=True)
    elapsed_ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RuntimeTask(Base):
    __tablename__ = "runtime_tasks"
    __table_args__ = (UniqueConstraint("run_id", "call_id", name="uq_run_runtime_task"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("conversation_runs.id", ondelete="CASCADE"),
        index=True,
    )
    call_id: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    execution_plan_json: Mapped[str] = mapped_column(Text, default="{}")
    result_json: Mapped[str] = mapped_column(Text, default="{}")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkspacePatch(Base):
    __tablename__ = "workspace_patches"
    __table_args__ = (
        UniqueConstraint(
            "tool_execution_id",
            "path",
            name="uq_workspace_patch_tool_path",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("conversation_runs.id"), index=True)
    tool_execution_id: Mapped[str] = mapped_column(
        ForeignKey("tool_executions.id", ondelete="CASCADE"), index=True
    )
    path: Mapped[str] = mapped_column(Text)
    change_type: Mapped[str] = mapped_column(String(24))
    content_kind: Mapped[str] = mapped_column(String(24))
    before_sha256: Mapped[str] = mapped_column(String(64), default="")
    after_sha256: Mapped[str] = mapped_column(String(64), default="")
    before_blob_id: Mapped[str] = mapped_column(String(40), default="")
    after_blob_id: Mapped[str] = mapped_column(String(40), default="")
    before_tree_id: Mapped[str | None] = mapped_column(String(40))
    after_tree_id: Mapped[str | None] = mapped_column(String(40))
    before_size: Mapped[int | None] = mapped_column(Integer)
    after_size: Mapped[int | None] = mapped_column(Integer)
    before_mtime_ns: Mapped[int | None] = mapped_column(Integer)
    after_mtime_ns: Mapped[int | None] = mapped_column(Integer)
    before_mode: Mapped[int | None] = mapped_column(Integer)
    after_mode: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RunEvent(Base):
    __tablename__ = "run_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("conversation_runs.id"), index=True)
    event_type: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(24), default="succeeded")
    title: Mapped[str] = mapped_column(Text)
    detail: Mapped[str] = mapped_column(Text, default="")
    tool_execution_id: Mapped[str | None] = mapped_column(
        ForeignKey("tool_executions.id"), index=True
    )
    fields_json: Mapped[str] = mapped_column(Text, default="[]")
    citations_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
