from __future__ import annotations

import json

from .tool_state import ToolLoopState


def record_tool_failure(state: ToolLoopState, tool_name: str, error: str) -> bool:
    failures = state.failure_counts.setdefault(tool_name, {})
    reason = error.strip() or "unknown_tool_failure"
    failures[reason] = failures.get(reason, 0) + 1
    return failures[reason] >= 2


def clear_tool_failures(state: ToolLoopState, tool_name: str) -> None:
    state.failure_counts.pop(tool_name, None)


def render_failure_payload(
    error: str, *, repeated: bool, status: str = "failed"
) -> str:
    code = "tool_policy_denied" if status == "denied" else "tool_request_failed"
    return json.dumps(
        {
            "status": status,
            "reason": error,
            "retryable": not repeated,
            "code": "repeated_tool_failure" if repeated else code,
        },
        ensure_ascii=False,
    )
