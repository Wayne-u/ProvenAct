from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ...core.schemas import ORMModel


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(default="新对话", min_length=1, max_length=200)
    chat_profile_id: str | None = None
    thinking_enabled: bool = False
    thinking_effort: Literal["low", "medium", "high", "xhigh"] = "medium"


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=1, max_length=200)
    chat_profile_id: str | None = None
    thinking_enabled: bool | None = None
    thinking_effort: Literal["low", "medium", "high", "xhigh"] | None = None


class ConversationRead(ORMModel):
    id: str
    project_id: str
    title: str
    chat_profile_id: str | None
    thinking_enabled: bool
    thinking_effort: str
    created_at: datetime
    updated_at: datetime


class MessageRead(ORMModel):
    id: str
    role: str
    content: str
    citations: list[dict[str, Any]] = []
    model_label: str = ""
    status: str = "succeeded"
    error: str | None = None
    references: list[dict[str, Any]] = Field(default_factory=list)
    report_summary: str = ""
    run_id: str | None = None
    run_mode: str | None = None
    run_status: str | None = None
    created_at: datetime


class MemoryItemRead(BaseModel):
    text: str
    source_message_id: str
    source_role: str
    source_created_at: datetime


class ConversationMemoryRead(BaseModel):
    version: Literal[2]
    token_count: int
    token_limit: int
    boundary_message_id: str | None
    goals: list[MemoryItemRead]
    preferences: list[MemoryItemRead]
    constraints: list[MemoryItemRead]
    decisions: list[MemoryItemRead]
    facts: list[MemoryItemRead]
    entities: list[MemoryItemRead]
    open_items: list[MemoryItemRead]
    outcomes: list[MemoryItemRead]


class MemoryCompactRead(BaseModel):
    status: Literal["compacted", "refreshed", "not_needed"]
    boundary_message_id: str | None


class ContextBudgetRead(BaseModel):
    mode: Literal["chat", "deep_research"]
    context_window: int
    input_limit: int
    available_tokens: int
    system_tokens: int
    memory_tokens: int
    history_tokens: int
    tool_schema_tokens: int
    tool_current_tokens: int
    tool_min_tokens: int
    tool_soft_tokens: int
    tool_hard_tokens: int
    output_tokens: int
    safety_tokens: int
    scope: dict[str, Any] = Field(default_factory=dict)


class WorkspacePathReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["workspace_path"]
    path: str = Field(min_length=1, max_length=1000)


class KnowledgeBaseReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["knowledge_base"]
    knowledge_base_id: str


class KnowledgeFolderReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["knowledge_folder"]
    knowledge_base_id: str
    folder_id: str


RunReference = Annotated[
    WorkspacePathReference | KnowledgeBaseReference | KnowledgeFolderReference,
    Field(discriminator="kind"),
]


class ContextPreviewCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile_id: str
    conversation_id: str | None = None
    mode: Literal["chat", "deep_research"] = "chat"
    thinking_effort: Literal["off", "low", "medium", "high", "xhigh"] = "off"
    references: list[RunReference] = Field(default_factory=list, max_length=100)


class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["chat", "deep_research"] = "chat"
    content: str = Field(min_length=1, max_length=100_000)
    chat_profile_id: str | None = None
    thinking_effort: Literal["off", "low", "medium", "high", "xhigh"] = "off"
    references: list[RunReference] = Field(default_factory=list, max_length=100)
    max_parallel_agents: int = Field(default=3, ge=1, le=3)
    max_tool_calls: int = Field(default=24, ge=16, le=64)


class DisplayFieldRead(BaseModel):
    label: str
    value: str | list[str]


class ToolExecutionRead(BaseModel):
    id: str
    call_id: str
    tool_name: str
    display_name: str
    status: str
    summary: str
    elapsed_ms: int
    parameters: list[DisplayFieldRead] = Field(default_factory=list)
    results: list[DisplayFieldRead] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None


class ResearchStepRead(BaseModel):
    id: str
    key: str
    title: str
    position: int
    depends_on: list[str]
    acceptance_criteria: str
    status: str
    supplemental: bool
    evidence_count: int
    current_activity: str
    result_summary: str
    termination_reason: str
    review_summary: str
    missing_evidence: list[str]


class RunEventRead(BaseModel):
    id: int
    event_type: str
    status: str
    title: str
    detail: str
    step_id: str | None = None
    fields: list[DisplayFieldRead] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    tool: ToolExecutionRead | None = None
    created_at: datetime


class ToolApprovalRead(BaseModel):
    id: str
    call_id: str
    tool_name: str
    status: str
    decision: str = ""
    reason: str
    risk_types: list[str] = Field(default_factory=list)
    targets: list[str] = Field(default_factory=list)
    command: str = ""
    cwd: str = "."
    permission_requests: list[dict[str, Any]] = Field(default_factory=list)
    plan_hash: str = ""
    policy_hash: str = ""
    can_grant_conversation: bool = False


class ToolApprovalDecision(BaseModel):
    decision: Literal["once", "conversation", "reject"]


class ConversationRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    user_message_id: str
    assistant_message_id: str
    retry_of_run_id: str | None
    workspace_change_count: int = 0
    can_revert: bool = False
    reverted_at: datetime | None = None
    mode: str
    status: str
    stage: str
    model_profile_id: str
    thinking_effort: str
    scope: dict[str, Any]
    workspace_root: str
    max_parallel_agents: int
    max_tool_calls: int
    tool_calls_used: int
    current_activity: str
    report_summary: str
    has_evidence_gaps: bool
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cached_input_tokens: int
    model_calls: int
    peak_input_tokens: int
    error: str | None
    active_agent_count: int = 0
    pending_approvals: list[ToolApprovalRead] = Field(default_factory=list)
    steps: list[ResearchStepRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class WorkspaceChangeRead(BaseModel):
    id: str
    tool_execution_id: str
    tool_name: str
    path: str
    change_type: str
    content_kind: str
    revertable: bool
    before_sha256: str
    after_sha256: str
    before_size: int | None
    after_size: int | None
    created_at: datetime


class WorkspaceChangesRead(BaseModel):
    run_id: str
    changes: list[WorkspaceChangeRead]
    source_change_count: int
    metadata_change_count: int
    notice: str


class RunAccepted(BaseModel):
    run: ConversationRunRead
    user_message_id: str
    assistant_message_id: str
