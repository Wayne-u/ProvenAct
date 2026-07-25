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
    context_keys: set[str],
    kind: ToolResultKind,
) -> None:
    buffer.add_group(assistant, results, context_keys=context_keys, kind=kind)
    state.group_seq += 1
    state.groups.append(
        {
            "seq": state.group_seq,
            "assistant": assistant,
            "results": results,
            "context_keys": sorted(context_keys),
            "kind": kind,
        }
    )
