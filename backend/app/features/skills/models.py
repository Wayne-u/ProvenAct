from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


SkillSource = Literal["project", "user", "system"]


class SkillFrontmatter(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9-]{0,63}$",
    )
    description: str = Field(min_length=1, max_length=1536)
    license: str = Field(default="", max_length=500)
    compatibility: str = Field(default="", max_length=500)
    metadata: dict[str, str] = Field(default_factory=dict, max_length=32)
    version: str = Field(default="", max_length=64)
    argument_hint: str = Field(default="", alias="argument-hint", max_length=120)
    when_to_use: str = Field(default="", max_length=1536)
    allowed_tools: tuple[str, ...] = Field(
        default=(), alias="allowed-tools", max_length=32
    )
    paths: tuple[str, ...] = Field(default=(), max_length=32)
    user_invocable: bool = Field(default=True, alias="user-invocable")
    disable_model_invocation: bool = Field(
        default=False, alias="disable-model-invocation"
    )

    @field_validator("allowed_tools", mode="before")
    @classmethod
    def normalize_tools(cls, value):
        if value in (None, ""):
            return ()
        if isinstance(value, str):
            return tuple(part for part in value.replace(",", " ").split() if part)
        return value

    @field_validator("paths", mode="before")
    @classmethod
    def normalize_paths(cls, value):
        if value in (None, ""):
            return ()
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("metadata")
    @classmethod
    def validate_metadata(cls, value: dict[str, str]) -> dict[str, str]:
        for key, item in value.items():
            if not key or len(key) > 64 or len(item) > 500:
                raise ValueError("metadata 键值长度无效")
        return value

    @field_validator("allowed_tools")
    @classmethod
    def validate_tools(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) != len(set(value)):
            raise ValueError("allowed-tools 不能重复")
        for name in value:
            if (
                not name.strip()
                or len(name) > 64
                or any(ord(character) < 32 for character in name)
            ):
                raise ValueError(f"无效工具名：{name}")
        return value

    @field_validator("paths")
    @classmethod
    def validate_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        for raw_pattern in value:
            pattern = raw_pattern.strip().replace("\\", "/")
            if pattern.startswith("./"):
                pattern = pattern[2:]
            if not pattern or len(pattern) > 256 or "\x00" in pattern:
                raise ValueError("paths 包含无效模式")
            unsigned = pattern[1:] if pattern.startswith("!") else pattern
            if (
                not unsigned
                or unsigned.startswith("//")
                or (
                    len(unsigned) >= 2
                    and unsigned[0].isalpha()
                    and unsigned[1] == ":"
                )
                or ".." in unsigned.split("/")
            ):
                raise ValueError("paths 必须使用工作区内相对模式")
            normalized.append(pattern)
        if len(normalized) != len(set(normalized)):
            raise ValueError("paths 不能重复")
        if normalized and all(pattern.lstrip("!") in {"**", "**/*"} for pattern in normalized):
            return ()
        return tuple(normalized)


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
    paths: tuple[str, ...] = ()
    enabled: bool = True
    valid: bool = True
    errors: tuple[str, ...] = ()
    content: str | None = None
    shadowed_source: SkillSource | None = None

    def with_enabled(self, enabled: bool) -> "SkillRecord":
        return replace(self, enabled=enabled)

    def with_shadowed(self, source: SkillSource | None) -> "SkillRecord":
        return replace(self, shadowed_source=source)

    @property
    def removable(self) -> bool:
        return self.source in {"project", "user"}
