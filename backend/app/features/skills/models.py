from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


SkillSource = Literal["project", "user", "system"]


class SkillFrontmatter(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    description: str = Field(min_length=1, max_length=250)
    version: str = Field(default="", max_length=64)
    argument_hint: str = Field(default="", alias="argument-hint", max_length=120)
    when_to_use: str = Field(default="", max_length=500)
    allowed_tools: tuple[str, ...] = Field(
        default=(), alias="allowed-tools", max_length=32
    )
    user_invocable: bool = Field(default=True, alias="user-invocable")
    disable_model_invocation: bool = Field(
        default=False, alias="disable-model-invocation"
    )

    @field_validator("allowed_tools")
    @classmethod
    def validate_tools(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) != len(set(value)):
            raise ValueError("allowed-tools 不能重复")
        for name in value:
            if not name or len(name) > 64 or not name.replace("_", "").isalnum():
                raise ValueError(f"无效工具名：{name}")
        return value


@dataclass(frozen=True)
class SkillRecord:
    name: str
    description: str
    version: str
    argument_hint: str
    when_to_use: str
    allowed_tools: tuple[str, ...]
    user_invocable: bool
    model_invocable: bool
    source: SkillSource
    root: Path
    relative_path: str
    sha256: str
    enabled: bool = True
    valid: bool = True
    errors: tuple[str, ...] = ()
    content: str | None = None
    shadowed_source: SkillSource | None = None

    def with_enabled(self, enabled: bool) -> "SkillRecord":
        return replace(self, enabled=enabled)

    def with_shadowed(self, source: SkillSource | None) -> "SkillRecord":
        return replace(self, shadowed_source=source)
