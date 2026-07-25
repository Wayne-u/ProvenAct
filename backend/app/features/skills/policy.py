from __future__ import annotations

import inspect

from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.policy import (
    AllowAllCallGuard,
    PolicyEvaluation,
    ToolCallGuard,
    merge_policy_evaluations,
)
from app.runtime.tools.state import ToolLoopState


class SkillToolGuard:
    def __init__(
        self,
        state: ToolLoopState,
        inner: ToolCallGuard | None = None,
    ) -> None:
        self.state = state
        self.inner = inner or AllowAllCallGuard()

    async def evaluate(
        self,
        context: ToolContext,
        tool_name: str,
        arguments: dict,
        fingerprint: str,
        occurrence: int,
    ) -> PolicyEvaluation:
        allowed = self.state.tool_allowlist
        skill_decision = (
            PolicyEvaluation("deny", "当前 Skill 不允许调用该工具")
            if allowed is not None and tool_name not in allowed
            else PolicyEvaluation("deny", "Skill 必须在任何任务工具之前调用")
            if tool_name == "invoke_skill" and self.state.tool_calls_used
            else PolicyEvaluation("allow")
        )
        evaluated = self.inner.evaluate(
            context,
            tool_name,
            arguments,
            fingerprint,
            occurrence,
        )
        inner_decision = await evaluated if inspect.isawaitable(evaluated) else evaluated
        return merge_policy_evaluations(skill_decision, inner_decision)
