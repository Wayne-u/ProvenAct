from __future__ import annotations

from app.runtime.tools.state import AfterToolTransition, ToolLoopState

from .skill_transition import skill_after_tool


def run_after_tool(run_id: str):
    skill_transition = skill_after_tool(run_id)

    def transition(
        invoked,
        state: ToolLoopState,
        assistant_message: dict,
        tool_message: dict,
        max_context_tokens: int,
    ) -> AfterToolTransition | None:
        skill_result = skill_transition(
            invoked,
            state,
            assistant_message,
            tool_message,
            max_context_tokens,
        )
        if skill_result:
            return skill_result
        if invoked.name == "task_status" and invoked.result.data.get("wait_requested"):
            return AfterToolTransition(detail="模型选择等待 Shell 任务终态")
        return None

    return transition
