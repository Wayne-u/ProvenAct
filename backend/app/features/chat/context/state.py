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
    active_files: list[SourceText] = Field(default_factory=list, max_length=5)
    workspace_reread_required: bool = False
    workspace_reread_paths: list[str] = Field(default_factory=list, max_length=5)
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
    active_files: list[str] = Field(default_factory=list, max_length=5)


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


class ProgressDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    completed: list[str] = Field(default_factory=list)
    in_progress: list[str] = Field(default_factory=list)
    blocked: list[str] = Field(default_factory=list)


class VerificationDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passed: list[str] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)
    failed: list[str] = Field(default_factory=list)


class ContextStateDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    goal: str | None = None
    success_criteria: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    preferences: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    key_findings: list[str] = Field(default_factory=list)
    progress: ProgressDraft = Field(default_factory=ProgressDraft)
    open_issues: list[str] = Field(default_factory=list)
    verification: VerificationDraft = Field(default_factory=VerificationDraft)
    active_files: list[str] = Field(default_factory=list, max_length=5)
    workspace_reread_required: bool = False
    workspace_reread_paths: list[str] = Field(default_factory=list, max_length=5)
    next_action: str | None = None
    uncertainties: list[str] = Field(default_factory=list)

    def to_state(self) -> ContextState:
        def item(text: str) -> SourceText:
            return SourceText(text=text)

        return ContextState(
            goal=item(self.goal) if self.goal else None,
            success_criteria=[item(text) for text in self.success_criteria],
            constraints=[item(text) for text in self.constraints],
            preferences=[item(text) for text in self.preferences],
            decisions=[item(text) for text in self.decisions],
            key_findings=[item(text) for text in self.key_findings],
            progress=ProgressState(
                completed=[item(text) for text in self.progress.completed],
                in_progress=[item(text) for text in self.progress.in_progress],
                blocked=[item(text) for text in self.progress.blocked],
            ),
            open_issues=[item(text) for text in self.open_issues],
            verification=VerificationState(
                passed=[item(text) for text in self.verification.passed],
                pending=[item(text) for text in self.verification.pending],
                failed=[item(text) for text in self.verification.failed],
            ),
            active_files=[item(text) for text in self.active_files],
            workspace_reread_required=self.workspace_reread_required,
            workspace_reread_paths=self.workspace_reread_paths,
            next_action=item(self.next_action) if self.next_action else None,
            uncertainties=[item(text) for text in self.uncertainties],
        )


class CompactionDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_state: ContextStateDraft
    rollup: ContextRollup
    facts: list[CompactionFact] = Field(default_factory=list, max_length=100)

    def to_output(self) -> CompactionOutput:
        return CompactionOutput(
            current_state=self.current_state.to_state(),
            rollup=self.rollup,
            facts=self.facts,
        )
