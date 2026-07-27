from __future__ import annotations

from typing import Any

from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.failures import render_failure_payload
from app.runtime.tools.planning import ToolCallPlan
from app.runtime.tools.policy import PolicyEvaluation
from app.runtime.tools.state import ToolActivity, ToolObserver


async def project_policy_denial(
    plan: ToolCallPlan,
    decision: PolicyEvaluation,
    observer: ToolObserver,
) -> dict[str, Any]:
    error = decision.reason or "工具策略拒绝了本次调用"
    code = decision.failure_code or "POLICY_DENIED"
    await observer(
        ToolActivity(
            "failed",
            plan.call_id,
            plan.name,
            plan.arguments,
            error=error,
            error_code=code,
        )
    )
    return {
        "role": "tool",
        "tool_call_id": plan.call_id,
        "content": render_failure_payload(
            ToolFailure(error, code=code, retryable=False)
        ),
    }
