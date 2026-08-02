from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.features.chat.api.schemas import RunReference
from app.runtime.tools.contracts import AgentMode
from app.runtime.tools.permission_mode import PermissionMode


ThinkingEffort = Literal["off", "low", "medium", "high", "xhigh", "max"]


class RetainedAttachment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    ordinal: int = Field(ge=1)


class FollowUpWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(default="", max_length=100_000)
    chat_profile_id: str | None = None
    thinking_effort: ThinkingEffort = "off"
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
    retained_attachments: list[RetainedAttachment] = Field(default_factory=list, max_length=10)


class FollowUpAttachmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    ordinal: int
    display_name: str
    mime_type: str
    size_bytes: int
    is_image: bool


class FollowUpRead(BaseModel):
    id: str
    conversation_id: str
    branch_id: str
    mode: Literal["queue", "steer"]
    status: Literal["pending", "editing", "consumed"]
    content: str
    references: list[RunReference] = Field(default_factory=list)
    model_profile_id: str
    thinking_effort: ThinkingEffort
    permission_mode: PermissionMode
    agent_mode: AgentMode
    requested_skill: str | None
    skill_arguments: str
    target_run_id: str | None
    promoted_run_id: str | None
    attachments: list[FollowUpAttachmentRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class SteerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    followup_id: str
    generation_id: str
