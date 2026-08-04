from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.schemas import ORMModel
from app.features.chat.context.state import ContextState
from app.runtime.tools.permission_mode import DEFAULT_PERMISSION_MODE, PermissionMode
from app.runtime.tools.contracts import AgentMode


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(default="新对话", min_length=1, max_length=200)
    chat_profile_id: str | None = None
    thinking_enabled: bool = False
    thinking_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE
    agent_mode: AgentMode = "default"


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=1, max_length=200)
    chat_profile_id: str | None = None
    thinking_enabled: bool | None = None
    thinking_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    permission_mode: PermissionMode | None = None
    agent_mode: AgentMode | None = None


class ConversationRead(ORMModel):
    id: str
    project_id: str
    title: str
    chat_profile_id: str | None
    thinking_enabled: bool
    thinking_effort: str
    permission_mode: PermissionMode
    agent_mode: AgentMode
    active_run_status: str | None = None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime


class MessageAttachmentRead(ORMModel):
    id: str
    ordinal: int
    display_name: str
    mime_type: str
    size_bytes: int
    is_image: bool


class AppliedGuidanceRead(BaseModel):
    id: int
    content: str
    created_at: datetime


class MessageRead(ORMModel):
    id: str
    role: str
    content: str
    citations: list[dict[str, Any]] = []
    model_label: str = ""
    status: str = "succeeded"
    error: str | None = None
    references: list[dict[str, Any]] = Field(default_factory=list)
    attachments: list[MessageAttachmentRead] = Field(default_factory=list)
    guidance: list[AppliedGuidanceRead] = Field(default_factory=list)
    run_id: str | None = None
    run_status: str | None = None
    run_kind: str | None = None
    created_at: datetime


class ConversationContextStateRead(BaseModel):
    generation: int
    compacted_through_seq: int | None
    state: ContextState
    created_at: datetime


class ContextCompactRead(BaseModel):
    status: Literal["compacted", "not_needed"]
    before_ratio: float
    after_ratio: float
    generation: int
    trigger_tokens: int
    target_tokens: int


class RunRollbackCreate(BaseModel):
    mode: Literal["code", "context", "both"]


class RunRollbackRead(BaseModel):
    mode: Literal["code", "context", "both"]
    checkpoint_id: str
    branch_id: str
    generation: int
    workspace_reverted: bool
    code_validation_invalidated: int
    context_workspace_consistent: bool


class RunCheckpointRead(BaseModel):
    run_id: str
    run_kind: str
    status: str
    prompt: str
    generation: int
    workspace_change_count: int
    added_lines: int
    deleted_lines: int
    changed_paths: list[str] = Field(default_factory=list)
    is_current: bool
    created_at: datetime


class RunForkRead(BaseModel):
    conversation: ConversationRead
    workspace_consistent: bool


class ContextBudgetRead(BaseModel):
    context_window: int
    input_limit: int
    used_tokens: int
    model_visible_tokens: int
    remaining_tokens: int
    active_run_id: str | None
    generation_id: str | None
    context_epoch: int
    compaction_trigger_tokens: int
    compaction_target_tokens: int
    compaction_trigger_ratio: float
    compaction_target_ratio: float
    system_tokens: int
    semantic_tokens: int
    dialogue_tokens: int
    historical_tool_context_tokens: int
    tool_schema_tokens: int
    skill_catalog_tokens: int
    active_skill_tokens: int
    active_tool_context_tokens: int
    tool_min_tokens: int
    output_tokens: int
    safety_tokens: int
    generation: int
    total_input_tokens: int
    total_cached_input_tokens: int
    agent_input_tokens: int
    agent_cached_input_tokens: int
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
    references: list[RunReference] = Field(default_factory=list, max_length=100)


class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(default="", max_length=100_000)
    chat_profile_id: str | None = None
    thinking_effort: Literal[
        "off", "low", "medium", "high", "xhigh", "max"
    ] = "off"
    permission_mode: PermissionMode | None = None
    agent_mode: AgentMode | None = None
    references: list[RunReference] = Field(default_factory=list, max_length=100)
    requested_skill: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9-]{0,63}$",
    )
    skill_arguments: str = Field(default="", max_length=10_000)
    attachment_ordinals: list[int] = Field(default_factory=list, max_length=10)


class ManualShellCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    command: str = Field(min_length=1, max_length=100_000)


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
    artifact_available: bool = False
    artifact_media_type: str | None = None
    artifact_byte_count: int | None = None
    error: str | None = None
    error_code: str = ""


class RunEventRead(BaseModel):
    id: int
    event_type: str
    status: str
    title: str
    detail: str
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
    run_kind: str
    conversation_id: str
    user_message_id: str
    assistant_message_id: str
    retry_of_run_id: str | None
    workspace_change_count: int = 0
    can_revert: bool = False
    reverted_at: datetime | None = None
    code_validation_stale: bool = False
    status: str
    stage: str
    generation_id: str | None
    initial_generation_id: str | None
    context_epoch: int
    context_used_tokens: int
    model_profile_id: str
    thinking_effort: str
    permission_mode: PermissionMode
    agent_mode: AgentMode
    scope: dict[str, Any]
    workspace_root: str
    max_tool_calls: int
    tool_calls_used: int
    tool_execution_count: int
    current_activity: str
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cached_input_tokens: int
    model_calls: int
    peak_input_tokens: int
    active_skill: dict[str, Any] | None = None
    tool_schema_tokens: int = 0
    tool_schema_hash: str = ""
    tool_protocol_version: int = 5
    skill_catalog_tokens: int = 0
    active_skill_tokens: int = 0
    context_tail_tokens: int = 0
    error: str | None
    pending_approvals: list[ToolApprovalRead] = Field(default_factory=list)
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
    added_lines: int
    deleted_lines: int
    notice: str


class RunAccepted(BaseModel):
    run: ConversationRunRead
    user_message_id: str
    assistant_message_id: str
    warnings: list[str] = Field(default_factory=list)
