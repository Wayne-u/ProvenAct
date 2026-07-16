from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ToolPolicy = Literal["disabled", "auto", "required"]


@dataclass(frozen=True)
class ChatCapability:
    tool_policy: ToolPolicy
    folder_ids: tuple[str, ...]
    knowledge_bases: tuple[tuple[str, str], ...] = ()
