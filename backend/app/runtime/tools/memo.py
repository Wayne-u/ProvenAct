from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field

from pydantic import BaseModel

from app.runtime.tools.contracts import InvokedTool, ToolContext, ToolSpec


@dataclass
class MemoEntry:
    spec_name: str
    parameters: BaseModel
    invoked: InvokedTool


@dataclass
class RunToolMemo:
    entries: dict[str, MemoEntry] = field(default_factory=dict)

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

    def get(
        self,
        key: str | None,
        spec: ToolSpec,
        parameters: BaseModel,
    ) -> InvokedTool | None:
        entry = self.entries.get(key) if key else None
        if entry:
            return copy.deepcopy(entry.invoked)
        if not spec.cache_resolver:
            return None
        for candidate in reversed(self.entries.values()):
            if candidate.spec_name != spec.name:
                continue
            projected = spec.cache_resolver(
                candidate.parameters,
                copy.deepcopy(candidate.invoked),
                parameters,
            )
            if projected:
                return projected
        return None

    def contains(self, key: str | None, spec: ToolSpec, parameters: BaseModel) -> bool:
        return self.get(key, spec, parameters) is not None

    def store(
        self,
        key: str | None,
        spec: ToolSpec,
        parameters: BaseModel,
        invoked: InvokedTool,
    ) -> None:
        if key:
            self.entries[key] = MemoEntry(
                spec.name,
                parameters.model_copy(deep=True),
                copy.deepcopy(invoked),
            )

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

        def affected(entry: MemoEntry) -> bool:
            for dependency in entry.invoked.result.cache_paths:
                normalized = dependency.replace("\\", "/").strip("/").casefold()
                if not normalized or normalized == ".":
                    return True
                if any(path == normalized or path.startswith(f"{normalized}/") for path in changed):
                    return True
            return False

        self.entries = {
            key: entry for key, entry in self.entries.items() if not affected(entry)
        }
