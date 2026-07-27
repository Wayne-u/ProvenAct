from __future__ import annotations

import json

from app.runtime.tools.errors import ToolFailure


def render_failure_payload(failure: ToolFailure) -> str:
    status = "denied" if failure.code == "POLICY_DENIED" else "failed"
    return json.dumps(
        {
            "status": status,
            "error": {
                "code": failure.code,
                "message": str(failure),
                "retryable": failure.retryable,
                "details": failure.details,
            },
        },
        ensure_ascii=False,
    )
