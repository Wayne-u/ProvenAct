from __future__ import annotations

import json

def render_failure_payload(error: str, *, status: str = "failed") -> str:
    code = "tool_policy_denied" if status == "denied" else "tool_request_failed"
    return json.dumps(
        {
            "status": status,
            "reason": error,
            "retryable": True,
            "code": code,
        },
        ensure_ascii=False,
    )
