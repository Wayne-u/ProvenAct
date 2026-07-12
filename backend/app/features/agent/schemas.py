from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class AgentTaskCreate(BaseModel):
    knowledge_base_id: str
    objective: str = Field(min_length=8, max_length=4000)
    title: str | None = Field(default=None, max_length=200)
    conversation_id: str | None = None
    model_profile_id: str | None = None
    thinking_effort: Literal["off", "low", "medium", "high", "xhigh"] = "medium"
    max_tool_calls: int = Field(default=16, ge=1, le=32)
    max_steps: int = Field(default=12, ge=1, le=24)
    max_minutes: int = Field(default=20, ge=1, le=60)
    retrieval_folder_ids: list[str] = Field(default_factory=list)


class AgentTaskRead(BaseModel):
    id: str
    knowledge_base_id: str
    conversation_id: str | None
    model_profile_id: str
    title: str
    objective: str
    status: str
    thinking_effort: str
    max_tool_calls: int
    max_steps: int
    max_minutes: int
    tool_calls_used: int
    step_count: int
    input_tokens: int
    output_tokens: int
    current_step: str
    plan: list[str]
    report_markdown: str
    citations: list[dict[str, Any]]
    error: str | None
    retrieval_folder_ids: list[str]
    model_chain: list[str]
    locally_retryable: bool
    failure_stage: str | None
    created_at: datetime
    updated_at: datetime


class AgentEventRead(BaseModel):
    id: str
    sequence: int
    event_type: str
    summary: str
    payload: dict[str, Any]
    created_at: datetime
