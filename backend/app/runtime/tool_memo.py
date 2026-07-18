from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field

from pydantic import BaseModel

from .tool_contracts import InvokedTool, ToolContext, ToolSpec


@dataclass
class RunToolMemo:
    entries: dict[str, InvokedTool] = field(default_factory=dict)

    def key(
        self,
        context: ToolContext,
        spec: ToolSpec,
        parameters: BaseModel,
    ) -> str | None:
        if spec.effect != "read_only" or spec.cache_scope != "run":
            return None
        normalized = parameters.model_dump(mode="json")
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

    def invalidate_after(
        self,
        spec: ToolSpec,
        workspace_changes: tuple[str, ...] | None = None,
    ) -> None:
        if spec.effect != "mutating":
            return
        if workspace_changes is None:
            self.entries.clear()
            return
        changed = tuple(path.replace("\\", "/").casefold() for path in workspace_changes)
        if not changed:
            return

        def affected(invoked: InvokedTool) -> bool:
            for dependency in invoked.result.cache_paths:
                normalized = dependency.replace("\\", "/").strip("/").casefold()
                if not normalized or normalized == ".":
                    return True
                if any(path == normalized or path.startswith(f"{normalized}/") for path in changed):
                    return True
            return False

        self.entries = {
            key: invoked for key, invoked in self.entries.items() if not affected(invoked)
        }
