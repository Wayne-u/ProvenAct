from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Any

from ..features.tools.base import InvokedTool, ToolContext, ToolSpec


@dataclass
class RunToolMemo:
    entries: dict[str, InvokedTool] = field(default_factory=dict)

    def key(
        self,
        context: ToolContext,
        spec: ToolSpec,
        arguments: dict[str, Any],
    ) -> str | None:
        if spec.side_effect != "read" or spec.cache_scope != "run":
            return None
        normalized = spec.validate(arguments).model_dump(mode="json")
        payload = json.dumps(
            normalized,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return f"{context.run_id}:{spec.name}:{payload}"

    def get(self, key: str | None) -> InvokedTool | None:
        invoked = self.entries.get(key) if key else None
        return copy.deepcopy(invoked) if invoked else None

    def contains(self, key: str | None) -> bool:
        return bool(key and key in self.entries)

    def store(self, key: str | None, invoked: InvokedTool) -> None:
        if key:
            self.entries[key] = copy.deepcopy(invoked)

    def invalidate_after(self, spec: ToolSpec) -> None:
        if spec.side_effect in {"write", "execute"}:
            self.entries.clear()
