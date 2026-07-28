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
    context_epoch: int


@dataclass
class RunToolMemo:
    entries: dict[str, MemoEntry] = field(default_factory=dict)

    def key(
        self,
        context: ToolContext,
        spec: ToolSpec,
        parameters: BaseModel,
    ) -> str | None:
        if spec.declared_effect != "read_only" or spec.cache_scope != "run":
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
        candidates = [
            (
                candidate.parameters.model_copy(deep=True),
                copy.deepcopy(candidate.invoked),
            )
            for candidate in self.entries.values()
            if candidate.spec_name == spec.name
        ]
        if spec.cache_aggregator and (
            projected := spec.cache_aggregator(candidates, parameters)
        ):
            return projected
        if not spec.cache_resolver:
            return None
        for cached, invoked in reversed(candidates):
            projected = spec.cache_resolver(
                cached,
                invoked,
                parameters,
            )
            if projected:
                return projected
        return None

    def contains(self, key: str | None, spec: ToolSpec, parameters: BaseModel) -> bool:
        return self.get(key, spec, parameters) is not None

    def context_epoch(self, key: str | None) -> int | None:
        entry = self.entries.get(key) if key else None
        return entry.context_epoch if entry else None

    def prior_epoch_read_paths(self, current_epoch: int) -> list[str]:
        return sorted(
            {
                path
                for entry in self.entries.values()
                if entry.spec_name == "read_file"
                and entry.context_epoch < current_epoch
                and isinstance(
                    path := entry.parameters.model_dump(mode="json").get("path"),
                    str,
                )
                and path
            }
        )

    def store(
        self,
        key: str | None,
        spec: ToolSpec,
        parameters: BaseModel,
        invoked: InvokedTool,
        context_epoch: int,
    ) -> None:
        if key:
            self.entries[key] = MemoEntry(
                spec.name,
                parameters.model_copy(deep=True),
                copy.deepcopy(invoked),
                context_epoch,
            )

    def invalidate_after(
        self,
        spec: ToolSpec,
        workspace_changes: tuple[str, ...] | None = None,
    ) -> None:
        if spec.declared_effect != "mutating":
            return
        if workspace_changes is None:
            self.entries.clear()
            return
        self.invalidate_paths(workspace_changes)

    def invalidate_paths(self, paths: tuple[str, ...]) -> None:
        changed = tuple(path.replace("\\", "/").strip("/").casefold() for path in paths)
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
