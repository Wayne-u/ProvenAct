from __future__ import annotations

from sqlalchemy import func, select

from app.core.config import get_settings
from app.features.skills.runtime import (
    MAX_SKILL_LOADS_PER_RUN,
    SkillActivation,
    SkillCatalogSnapshot,
    activation_context_message,
)
from app.features.skills.storage import load_skill_content
from app.persistence.database import SessionLocal
from app.runtime.context import serialized_tokens
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.state import AfterToolTransition, ToolLoopState

from .events import add_event
from .models import ConversationRun, RunEvent


def _next_request_messages(
    initial: list[dict],
    state: ToolLoopState,
    assistant: dict,
    result: dict,
    internal_messages: list[dict],
) -> list[dict]:
    groups = [
        message
        for group in state.groups
        for message in [
            group["assistant"],
            *group["results"],
            *(group.get("internal_messages") or []),
        ]
    ]
    return [*initial, *groups, assistant, result, *internal_messages]


def skill_after_tool(run_id: str):
    def transition(
        invoked,
        state: ToolLoopState,
        assistant_message: dict,
        tool_message: dict,
        max_context_tokens: int,
    ) -> AfterToolTransition | None:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            if not run or run.status != "running":
                raise RuntimeError("Skill 转换时运行状态已变化")
            catalog = SkillCatalogSnapshot.model_validate_json(run.skill_catalog_json)

            if invoked.name != "invoke_skill":
                return

            load_count = session.scalar(
                select(func.count())
                .select_from(RunEvent)
                .where(
                    RunEvent.run_id == run_id,
                    RunEvent.event_type == "skill_activated",
                )
            ) or 0
            if load_count >= MAX_SKILL_LOADS_PER_RUN:
                raise ToolFailure(
                    f"本次运行已加载 {MAX_SKILL_LOADS_PER_RUN} 次 Skill，没有继续加载进展空间",
                    code="NO_PROGRESS",
                    retryable=False,
                )
            skill = catalog.get(str(invoked.result.data.get("skill") or ""))
            if not skill or not skill.model_invocable:
                raise ToolFailure(
                    "Skill 不存在、已禁用或不允许模型调用",
                    retryable=False,
                )
            if skill.sha256 != invoked.result.data.get("sha256"):
                raise ToolFailure("Skill 加载收据与运行快照不一致", retryable=False)

            activation = SkillActivation(
                skill=skill,
                invocation="model",
                arguments=str(invoked.result.data.get("args") or ""),
            )
            content = load_skill_content(session, skill.sha256)
            activation_message = activation_context_message(activation, content)
            initial_messages = list(state.initial_messages)
            input_limit = (
                state.input_limit
                or max_context_tokens + run.tool_schema_tokens
            )
            next_tokens = serialized_tokens(
                _next_request_messages(
                    initial_messages,
                    state,
                    assistant_message,
                    tool_message,
                    [activation_message],
                )
            )
            remaining = input_limit - run.tool_schema_tokens - next_tokens
            minimum = get_settings().agent_tool_min_tokens
            if remaining < minimum:
                raise ToolFailure(
                    f"Skill 加载后仅剩 {max(0, remaining)} tokens，"
                    f"低于 {minimum} token 工具上下文要求"
                )

            add_event(
                session,
                run_id,
                "skill_activated",
                skill.name,
                fields=[
                    {"label": "来源", "value": skill.source},
                    {"label": "调用方式", "value": activation.invocation},
                ],
            )
            session.commit()

        state.skill_load_count = load_count + 1
        state.input_limit = input_limit
        state.round_index = -1
        return AfterToolTransition(internal_messages=(activation_message,))

    return transition
