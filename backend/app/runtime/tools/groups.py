from __future__ import annotations

from typing import Any

from app.runtime.tools.context import ToolContextBuffer
from app.runtime.tools.contracts import ToolResultKind
from app.runtime.tools.state import ToolLoopState


def append_group(
    state: ToolLoopState,
    buffer: ToolContextBuffer,
    assistant: dict[str, Any],
    results: list[dict[str, Any]],
    *,
    internal_messages: list[dict[str, Any]] | None = None,
    context_keys: set[str],
    kind: ToolResultKind,
) -> None:
    internal = internal_messages or []
    buffer.add_group(
        assistant,
        results,
        internal_messages=internal,
        context_keys=context_keys,
        kind=kind,
    )
    state.group_seq += 1
    state.groups.append(
        {
            "seq": state.group_seq,
            "assistant": assistant,
            "results": results,
            "internal_messages": internal,
            "context_keys": sorted(context_keys),
            "kind": kind,
        }
    )
