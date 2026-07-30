from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ShellPathAccess(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw: str
    resolved: str
    external: bool = False
    sensitive: bool = False
    write: bool = False
    policy_file: bool = False


class ShellConnector(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    text: str
    start: int = Field(ge=0)
    end: int = Field(ge=0)


class ShellCommandPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    name: str
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    invocation_operator: str = "Unknown"
    arguments: list[str] = Field(default_factory=list)
    cwd: str
    opaque: bool = False
    review_reasons: list[str] = Field(default_factory=list)
    ancestor_kinds: list[str] = Field(default_factory=list)
    redirections: list[str] = Field(default_factory=list)
    paths: list[ShellPathAccess] = Field(default_factory=list)
    always_pattern: str = ""

    @property
    def auto_reviewed(self) -> bool:
        return bool(self.review_reasons) and not self.opaque


class ShellPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    shell_path: str
    shell_version: str
    command: str
    display_command: str = ""
    cwd: str
    commands: list[ShellCommandPlan]
    connectors: list[ShellConnector] = Field(default_factory=list)
    paths: list[ShellPathAccess] = Field(default_factory=list)
    opaque: bool = False
    patterns: list[str] = Field(default_factory=list)
    always_patterns: list[str] = Field(default_factory=list)
    plan_sha256: str
