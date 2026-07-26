from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .models import SkillRecord


class SkillSummaryRead(BaseModel):
    name: str
    description: str
    version: str
    argument_hint: str
    when_to_use: str
    allowed_tools: list[str]
    paths: list[str]
    user_invocable: bool
    model_invocable: bool
    source: Literal["project", "user", "system"]
    relative_path: str
    sha256: str
    enabled: bool
    valid: bool
    removable: bool
    errors: list[str]
    shadowed_source: Literal["project", "user", "system"] | None

    @classmethod
    def from_record(cls, record: SkillRecord) -> "SkillSummaryRead":
        return cls(
            name=record.name,
            description=record.description,
            version=record.version,
            argument_hint=record.argument_hint,
            when_to_use=record.when_to_use,
            allowed_tools=list(record.allowed_tools),
            paths=list(record.paths),
            user_invocable=record.user_invocable,
            model_invocable=record.model_invocable,
            source=record.source,
            relative_path=record.relative_path,
            sha256=record.sha256,
            enabled=record.enabled,
            valid=record.valid,
            removable=record.removable,
            errors=list(record.errors),
            shadowed_source=record.shadowed_source,
        )


class SkillDetailRead(SkillSummaryRead):
    content: str

    @classmethod
    def from_record(cls, record: SkillRecord) -> "SkillDetailRead":
        return cls(
            **SkillSummaryRead.from_record(record).model_dump(),
            content=record.content or "",
        )


class SkillStateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    expected_sha256: str = Field(min_length=64, max_length=64)

    @model_validator(mode="after")
    def validate_sha(self) -> "SkillStateUpdate":
        if any(character not in "0123456789abcdef" for character in self.expected_sha256):
            raise ValueError("expected_sha256 必须为 64 位小写十六进制")
        return self
