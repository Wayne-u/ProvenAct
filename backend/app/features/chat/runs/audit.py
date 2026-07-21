from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class ToolArgumentDisplay(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    value: str | list[str]


class ToolArgumentAudit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    arguments: dict[str, Any]
    display: list[ToolArgumentDisplay]


def tool_argument_audit_json(
    arguments: dict[str, Any],
    display: list[dict[str, Any]],
) -> str:
    return ToolArgumentAudit(arguments=arguments, display=display).model_dump_json()


def parse_tool_argument_audit(raw: str) -> ToolArgumentAudit:
    return ToolArgumentAudit.model_validate_json(raw)
