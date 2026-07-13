from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class RunCreate(BaseModel):
    mode: Literal["chat", "deep_research"] = "chat"
    content: str = Field(min_length=1, max_length=100_000)
    chat_profile_id: str | None = None
    thinking_effort: Literal["off", "low", "medium", "high", "xhigh"] = "off"
    retrieval_folder_ids: list[str] = Field(default_factory=list, max_length=100)
    scope_action: Literal["set", "inherit", "reset"] = "inherit"
    max_parallel_agents: int = Field(default=3, ge=1, le=3)
    max_tool_calls: int = Field(default=32, ge=16, le=64)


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


class ConversationRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    user_message_id: str
    assistant_message_id: str
    mode: str
    status: str
    stage: str
    model_profile_id: str
    thinking_effort: str
    retrieval_folder_ids: list[str] = Field(default_factory=list)
    max_parallel_agents: int
    max_tool_calls: int
    tool_calls_used: int
    current_activity: str
    report_summary: str
    has_evidence_gaps: bool
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    error: str | None
    active_agent_count: int = 0
    steps: list[ResearchStepRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class RunAccepted(BaseModel):
    run: ConversationRunRead
    user_message_id: str
    assistant_message_id: str
