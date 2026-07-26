from __future__ import annotations

from sqlalchemy import update

from app.core.config import get_settings
from app.features.chat.context.budget import tool_schema_tokens
from app.features.skills.policy import skill_tool_allowlist
from app.features.skills.runtime import (
    SkillActivation,
    SkillCatalogSnapshot,
    activation_context_message,
)
from app.features.skills.storage import load_skill_content
from app.persistence.database import SessionLocal
from app.runtime.context import serialized_tokens, stable_prefix_hash
from app.runtime.tools.contracts import ToolInputError, ToolRegistry
from app.runtime.tools.state import AfterToolTransition, ToolLoopState

from .events import add_event
from .models import ConversationRun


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


def _prefix_hash(
    messages: list[dict],
    registry: ToolRegistry,
    allowlist: list[str],
) -> str:
    return stable_prefix_hash(
        messages,
        registry.definitions(allowed_names=set(allowlist)),
    )


def skill_after_tool(run_id: str, registry: ToolRegistry):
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

            if state.active_skill is not None or run.active_skill_json != "{}":
                raise ToolInputError("本次运行已经激活一个 Skill")
            if state.skill_invocation_attempted:
                raise ToolInputError("本次运行已经尝试激活 Skill")
            state.skill_invocation_attempted = True
            skill = catalog.get(str(invoked.result.data.get("skill") or ""))
            if not skill or not skill.model_invocable:
                raise ToolInputError("Skill 不存在、已禁用或不允许模型调用")
            if skill.sha256 != invoked.result.data.get("sha256"):
                raise ToolInputError("Skill 激活收据与运行快照不一致")

            activation = SkillActivation(
                skill=skill,
                invocation="model",
                arguments=str(invoked.result.data.get("args") or ""),
            )
            content = load_skill_content(session, skill.sha256)
            activation_message = activation_context_message(activation, content)
            allowlist = skill_tool_allowlist(registry.names, activation, catalog)
            schema_tokens = tool_schema_tokens(registry, set(allowlist))
            input_limit = (
                state.input_limit
                or max_context_tokens + run.tool_schema_tokens
            )
            next_tokens = serialized_tokens(
                _next_request_messages(
                    state.initial_messages,
                    state,
                    assistant_message,
                    tool_message,
                    [activation_message],
                )
            )
            remaining = input_limit - schema_tokens - next_tokens
            minimum = get_settings().chat_tool_min_tokens
            if remaining < minimum:
                inactive_allowlist = [
                    name
                    for name in (state.tool_allowlist or [])
                    if name != "invoke_skill"
                ]
                inactive_schema = tool_schema_tokens(
                    registry,
                    set(inactive_allowlist),
                )
                run.tool_schema_tokens = inactive_schema
                session.commit()
                state.tool_allowlist = inactive_allowlist
                state.tool_schema_tokens = inactive_schema
                raise ToolInputError(
                    f"Skill 激活后仅剩 {max(0, remaining)} tokens，"
                    f"低于 {minimum} token 工具上下文要求"
                )

            active_tokens = serialized_tokens([activation_message])
            changed = session.execute(
                update(ConversationRun)
                .where(
                    ConversationRun.id == run_id,
                    ConversationRun.status == "running",
                    ConversationRun.active_skill_json == "{}",
                )
                .values(
                    active_skill_json=activation.model_dump_json(),
                    active_skill_tokens=active_tokens,
                    tool_schema_tokens=schema_tokens,
                )
            )
            if changed.rowcount != 1:
                raise RuntimeError("Skill 激活提交发生冲突")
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

        state.active_skill = activation.model_dump(mode="json")
        state.tool_allowlist = allowlist
        state.input_limit = input_limit
        state.tool_schema_tokens = schema_tokens
        state.prefix_hash = _prefix_hash(
            state.initial_messages,
            registry,
            allowlist,
        )
        state.round_index = -1
        return AfterToolTransition(internal_messages=(activation_message,))

    return transition
