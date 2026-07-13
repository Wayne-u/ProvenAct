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
    max_parallel_agents: int = Field(default=2, ge=1, le=3)
    max_tool_calls: int = Field(default=16, ge=16, le=64)
    max_minutes: int = Field(default=20, ge=1, le=60)
    retrieval_folder_ids: list[str] = Field(default_factory=list)


class AgentPlanStepRead(BaseModel):
    id: str
    key: str
    title: str
    depends_on: list[str]
    acceptance_criteria: str
    status: str
    supplemental: bool
    review_round: int
    evidence_count: int
    current_activity: str
    review_summary: str | None
    missing_evidence: list[str]
    error: str | None


class AgentTaskRead(BaseModel):
    id: str
    knowledge_base_id: str
    conversation_id: str | None
    model_profile_id: str
    title: str
    objective: str
    status: str
    stage: str
    thinking_effort: str
    max_parallel_agents: int
    active_agent_count: int
    max_tool_calls: int
    max_minutes: int
    tool_calls_used: int
    review_round: int
    input_tokens: int
    output_tokens: int
    current_step: str
    plan: list[str]
    plan_steps: list[AgentPlanStepRead]
    report_markdown: str
    citations: list[dict[str, Any]]
    error: str | None
    retrieval_folder_ids: list[str]
    created_at: datetime
    updated_at: datetime


class AgentEventRead(BaseModel):
    id: str
    sequence: int
    event_type: str
    summary: str
    payload: dict[str, Any]
    created_at: datetime
