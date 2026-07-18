from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SourceText(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    source_message_ids: list[str] = Field(default_factory=list)


class ProgressState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    completed: list[SourceText] = Field(default_factory=list)
    in_progress: list[SourceText] = Field(default_factory=list)
    blocked: list[SourceText] = Field(default_factory=list)


class VerificationState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passed: list[SourceText] = Field(default_factory=list)
    pending: list[SourceText] = Field(default_factory=list)
    failed: list[SourceText] = Field(default_factory=list)


class ContextState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    goal: SourceText | None = None
    success_criteria: list[SourceText] = Field(default_factory=list)
    constraints: list[SourceText] = Field(default_factory=list)
    preferences: list[SourceText] = Field(default_factory=list)
    decisions: list[SourceText] = Field(default_factory=list)
    key_findings: list[SourceText] = Field(default_factory=list)
    progress: ProgressState = Field(default_factory=ProgressState)
    open_issues: list[SourceText] = Field(default_factory=list)
    verification: VerificationState = Field(default_factory=VerificationState)
    active_files: list[SourceText] = Field(default_factory=list)
    next_action: SourceText | None = None
    uncertainties: list[SourceText] = Field(default_factory=list)


def canonical_state_json(state: ContextState | None = None) -> str:
    return (state or ContextState()).model_dump_json(exclude_none=True)


EMPTY_CONTEXT_STATE = canonical_state_json()


class ContextRollup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=12_000)
    source_message_ids: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    completed: list[str] = Field(default_factory=list)
    open_issues: list[str] = Field(default_factory=list)
    verification: list[str] = Field(default_factory=list)
    active_files: list[str] = Field(default_factory=list)


class CompactionFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal[
        "constraint",
        "preference",
        "decision",
        "finding",
        "verification",
        "file",
    ]
    text: str = Field(min_length=1, max_length=2_000)
    rationale: str = Field(default="", max_length=2_000)
    source_message_id: str | None = None


class CompactionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_state: ContextState
    rollup: ContextRollup
    facts: list[CompactionFact] = Field(default_factory=list, max_length=100)
