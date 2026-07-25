from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.context import serialized_tokens, stable_prefix_hash
from app.runtime.tools.contracts import ToolRegistry, ToolSpec
from app.runtime.tools.context import ToolContextExhausted
from app.runtime.tools.state import ToolLoopState
from app.runtime.workspace.paths import Workspace
from app.features.tools.knowledge import KnowledgeScope, knowledge_tools
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.chat.context.budget import prepare_chat_context, tool_schema_tokens
from app.features.chat.context.memory import RunHandoff
from app.features.chat.context.models import ModelCallUsage
from app.features.chat.context.tail import (
    ExecutionRef,
    apply_tail_to_state,
    compact_tail,
    tail_from_state,
    tail_token_count,
)
from app.features.models.client import ModelClient
from app.features.skills.runtime import (
    SkillActivation,
    SkillCatalogSnapshot,
    activation_system_message,
    catalog_system_message,
)
from app.features.skills.storage import load_skill_content
from app.features.skills.policy import skill_tool_allowlist
from app.features.skills.tools import skill_tools
from app.features.chat.runs.models import ConversationRun
from app.features.chat.runs.models import ToolExecution
from app.features.chat.runs.events import add_event
from app.features.chat.runs.memory import synchronize_run_memory


class _Checkpoint(BaseModel):
    version: Literal[3] = 3
    state: dict[str, Any]
    tool_names: tuple[str, ...]
    tool_policy: Literal["disabled", "auto", "required"]
    required_first_tool_names: tuple[str, ...] = ()
    max_rounds: int = Field(gt=0)
    max_tool_calls: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)
    max_tool_result_tokens: int = Field(ge=0)
    max_context_tokens: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_contract(self) -> "_Checkpoint":
        names = set(self.tool_names)
        if len(names) != len(self.tool_names):
            raise ValueError("审批检查点包含重复工具")
        if not set(self.required_first_tool_names).issubset(names):
            raise ValueError("审批检查点的首轮工具不在注册表中")
        try:
            ToolLoopState.from_dict(self.state)
        except TypeError as exc:
            raise ValueError("审批检查点状态无效") from exc
        return self


@dataclass(frozen=True)
class ChatToolSession:
    registry: ToolRegistry
    state: ToolLoopState
    tool_policy: Literal["disabled", "auto", "required"]
    required_first_tool_names: frozenset[str]
    max_rounds: int
    max_tool_calls: int
    max_output_tokens: int
    max_tool_result_tokens: int
    max_context_tokens: int
    resumed: bool

    def checkpoint_json(self, state: ToolLoopState) -> str:
        return _Checkpoint(
            state=state.to_dict(),
            tool_names=tuple(sorted(self.registry.names)),
            tool_policy=self.tool_policy,
            required_first_tool_names=tuple(sorted(self.required_first_tool_names)),
            max_rounds=self.max_rounds,
            max_tool_calls=self.max_tool_calls,
            max_output_tokens=self.max_output_tokens,
            max_tool_result_tokens=self.max_tool_result_tokens,
            max_context_tokens=self.max_context_tokens,
        ).model_dump_json()


def _checkpoint_registry(checkpoint: _Checkpoint, candidates: list[ToolSpec]) -> ToolRegistry:
    by_name = {spec.name: spec for spec in candidates}
    missing = set(checkpoint.tool_names) - set(by_name)
    if missing:
        raise RuntimeError(f"审批检查点工具不可恢复：{', '.join(sorted(missing))}")
    return ToolRegistry([by_name[name] for name in checkpoint.tool_names])


def skill_after_tool(run_id: str, registry: ToolRegistry):
    def activate(invoked, state: ToolLoopState) -> str | None:
        if invoked.name != "invoke_skill":
            return None
        if state.active_skill is not None:
            raise RuntimeError("本次运行已经激活 Skill")
        activation = SkillActivation.model_validate(invoked.result.data["activation"])
        with SessionLocal() as session:
            content = load_skill_content(session, activation.skill.sha256)
        message = activation_system_message(activation, content)
        system_end = 0
        while (
            system_end < len(state.initial_messages)
            and state.initial_messages[system_end].get("role") == "system"
        ):
            system_end += 1
        before_tokens = serialized_tokens(state.initial_messages)
        state.initial_messages.insert(system_end, message)
        state.active_skill = activation.model_dump(mode="json")
        catalog = SkillCatalogSnapshot.model_validate_json(
            _run_skill_catalog(run_id)
        )
        state.tool_allowlist = skill_tool_allowlist(
            registry.names,
            activation,
            catalog,
        )
        state.round_index = -1
        tokens = serialized_tokens(state.initial_messages) - before_tokens
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            if not run or run.status in {"canceling", "canceled", "failed"}:
                raise RuntimeError("Skill 激活时运行状态已变化")
            if run.active_skill_json != "{}":
                raise RuntimeError("运行已持久化另一个 Skill")
            run.active_skill_json = activation.model_dump_json()
            run.active_skill_tokens = tokens
            run.tool_schema_tokens = tool_schema_tokens(
                registry,
                set(state.tool_allowlist),
            )
            add_event(
                session,
                run_id,
                "skill_activated",
                activation.skill.name,
                fields=[
                    {"label": "来源", "value": activation.skill.source},
                    {"label": "调用方式", "value": activation.invocation},
                ],
            )
            session.commit()
        return f"Skill {activation.skill.name} 已激活"

    return activate


def _run_skill_catalog(run_id: str) -> str:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run:
            raise RuntimeError("Skill 运行不存在")
        return run.skill_catalog_json


def set_loop_usage(run: ConversationRun, state: ToolLoopState) -> None:
    run.input_tokens = state.input_tokens
    run.output_tokens = state.output_tokens
    run.reasoning_tokens = state.reasoning_tokens
    run.cached_input_tokens = state.cached_input_tokens
    run.model_calls = state.model_calls
    run.peak_input_tokens = state.peak_input_tokens


def store_call_usages(session, run: ConversationRun, state: ToolLoopState) -> None:
    if not run.generation_id:
        return
    existing = set(
        session.scalars(select(ModelCallUsage.call_index).where(ModelCallUsage.run_id == run.id))
    )
    profile = session.get(ModelProfile, run.model_profile_id)
    if not profile:
        return
    previous_by_purpose: dict[str, ModelCallUsage | None] = {}
    additions = []
    for index, usage in enumerate(state.call_usages, 1):
        if index in existing:
            continue
        purpose = str(usage.get("purpose") or "tool_decision")
        if purpose not in previous_by_purpose:
            previous_by_purpose[purpose] = session.scalar(
                select(ModelCallUsage)
                .where(
                    ModelCallUsage.conversation_id == run.conversation_id,
                    ModelCallUsage.provider == profile.provider,
                    ModelCallUsage.model == profile.model,
                    ModelCallUsage.purpose == purpose,
                )
                .order_by(ModelCallUsage.created_at.desc(), ModelCallUsage.call_index.desc())
            )
        previous = previous_by_purpose[purpose]
        prefix_hash = str(usage.get("prefix_hash") or state.prefix_hash)
        cold_start_reason = (
            "first_observed_call"
            if previous is None
            else "stable_prefix_changed"
            if previous.prefix_hash != prefix_hash
            else ""
        )
        item = ModelCallUsage(
            conversation_id=run.conversation_id,
            run_id=run.id,
            generation_id=run.generation_id,
            call_index=index,
            provider=profile.provider,
            model=profile.model,
            purpose=purpose,
            input_tokens=max(0, int(usage.get("input_tokens", 0) or 0)),
            cached_input_tokens=max(0, int(usage.get("cached_input_tokens", 0) or 0)),
            output_tokens=max(0, int(usage.get("output_tokens", 0) or 0)),
            latency_ms=max(0, int(usage.get("latency_ms", 0) or 0)),
            prefix_hash=prefix_hash,
            cold_start_reason=cold_start_reason,
        )
        additions.append(item)
        previous_by_purpose[purpose] = item
    session.add_all(additions)


def persist_loop_metrics(
    run_id: str,
    state: ToolLoopState,
    *,
    context_tail_tokens: int | None = None,
) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status in {"canceling", "canceled"}:
            return
        set_loop_usage(run, state)
        store_call_usages(session, run, state)
        run.tool_calls_used = max(run.tool_calls_used, state.tool_calls_used)
        if context_tail_tokens is not None:
            run.context_tail_tokens = context_tail_tokens
        session.commit()


def _execution_refs(session, run_id: str) -> dict[str, ExecutionRef]:
    refs = {}
    for execution in session.scalars(select(ToolExecution).where(ToolExecution.run_id == run_id)):
        result = json.loads(execution.result_json or "{}")
        refs[execution.call_id] = ExecutionRef(
            execution.id,
            bool(result.get("artifact_path")),
        )
    return refs


def loop_state_observer(
    run_id: str,
    max_context_tokens: int,
    client: ModelClient,
    user_goal: str,
):
    async def observe(state: ToolLoopState, _current_tokens: int) -> None:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            if not run or run.status in {"canceling", "canceled"}:
                return
            tail = tail_from_state(state.groups, _execution_refs(session, run_id))
            apply_tail_to_state(tail, state.groups)
            state.group_seq = max(
                state.group_seq,
                max((group.seq for group in tail.groups), default=0),
            )
            tokens = tail_token_count(tail)
            set_loop_usage(run, state)
            store_call_usages(session, run, state)
            run.tool_calls_used = max(run.tool_calls_used, state.tool_calls_used)
            run.context_tail_json = tail.model_dump_json()
            run.context_tail_tokens = tokens
            session.commit()

        settings = get_settings()
        fixed_tokens = serialized_tokens(state.initial_messages)
        input_limit = max(0, max_context_tokens - 64)
        trigger_tokens = max(
            0,
            input_limit - settings.context_compact_reserve_tokens,
        )
        high_water = fixed_tokens + tokens >= trigger_tokens
        memory_tokens = await synchronize_run_memory(
            run_id,
            client,
            state,
            user_goal=user_goal,
        )
        if memory_tokens is not None:
            persist_loop_metrics(run_id, state)

        def project_tail(covered_through: int):
            return compact_tail(
                tail,
                fixed_tokens=fixed_tokens,
                input_limit=input_limit,
                reserve_tokens=settings.context_compact_reserve_tokens,
                hot_tail_min_tokens=settings.context_hot_tail_min_tokens,
                hot_tail_max_tokens=settings.context_hot_tail_max_tokens,
                covered_through=covered_through,
            )

        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            covered_through = run.context_handoff_group_seq if run else 0
        compaction_error: ToolContextExhausted | None = None
        try:
            compacted = project_tail(covered_through)
        except ToolContextExhausted as exc:
            compaction_error = exc
            compacted = None
        uncovered = any(
            group.state == "raw" and group.seq > covered_through for group in tail.groups
        )
        compaction_started = False
        if high_water and uncovered and (compacted is None or not compacted.changed):
            with SessionLocal() as session:
                run = session.get(ConversationRun, run_id)
                if not run or run.status in {"canceling", "canceled"}:
                    return
                run.current_activity = "正在压缩上下文"
                add_event(
                    session,
                    run.id,
                    "context_compaction_started",
                    "正在压缩上下文",
                    status="running",
                    detail=(
                        f"当前输入 {fixed_tokens + tokens} tokens，"
                        f"触发线 {trigger_tokens} tokens；正在更新语义快照。"
                    ),
                )
                session.commit()
                compaction_started = True
            memory_tokens = await synchronize_run_memory(
                run_id,
                client,
                state,
                user_goal=user_goal,
                force=True,
            )
            if memory_tokens is not None:
                persist_loop_metrics(run_id, state)
            with SessionLocal() as session:
                run = session.get(ConversationRun, run_id)
                covered_through = run.context_handoff_group_seq if run else 0
            compacted = project_tail(covered_through)
        elif compaction_error:
            raise compaction_error
        if not compacted.changed:
            if compaction_started:
                with SessionLocal() as session:
                    run = session.get(ConversationRun, run_id)
                    if run and run.status not in {"canceling", "canceled"}:
                        run.current_activity = "模型正在判断是否需要工具"
                        add_event(
                            session,
                            run.id,
                            "context_compaction_finished",
                            "上下文压缩检查完成",
                            detail="最近原始上下文仍在热区，本次没有可压缩的旧工具记录。",
                        )
                        session.commit()
            return
        apply_tail_to_state(compacted.tail, state.groups)
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            if not run or run.status in {"canceling", "canceled"}:
                return
            run.context_tail_json = compacted.tail.model_dump_json()
            run.context_tail_tokens = compacted.after_tokens
            run.current_activity = "模型正在判断是否需要工具"
            add_event(
                session,
                run.id,
                "context_compaction",
                "上下文压缩完成",
                detail=(
                    f"原因 {compacted.reason}；总输入 "
                    f"{fixed_tokens + compacted.before_tokens} -> "
                    f"{fixed_tokens + compacted.after_tokens} tokens；"
                    f"触发线={trigger_tokens}，"
                    f"输入上限={input_limit}，Handoff 覆盖至组 {covered_through}；"
                    f"压缩 {compacted.compacted_groups} 组，"
                    f"保护 {compacted.protected_groups} 组。"
                ),
                fields=[
                    {"label": "触发原因", "value": compacted.reason},
                    {
                        "label": "输入 token",
                        "value": (
                            f"{fixed_tokens + compacted.before_tokens} -> "
                            f"{fixed_tokens + compacted.after_tokens}"
                        ),
                    },
                    {
                        "label": "阈值 token",
                        "value": (
                            f"trigger="
                            f"{trigger_tokens}, "
                            f"reserve={settings.context_compact_reserve_tokens}, "
                            f"limit={input_limit}"
                        ),
                    },
                ],
            )
            session.commit()

    return observe


def prepare_chat_tool_session(
    session: Session,
    *,
    run: ConversationRun,
    conversation: Conversation,
    knowledge_scopes: tuple[KnowledgeScope, ...],
    profile: ModelProfile,
    user_message: Message,
    workspace: Workspace,
    knowledge_required: bool,
    workspace_paths: tuple[str, ...],
) -> ChatToolSession:
    folder_ids = [
        folder_id for scope in knowledge_scopes for folder_id in scope.retrieval_folder_ids
    ]
    workspace_specs = chat_workspace_tools(
        workspace,
        shell_enabled=bool(run.shell_policy_json),
    )
    catalog = SkillCatalogSnapshot.model_validate_json(run.skill_catalog_json)
    active_skill = (
        SkillActivation.model_validate_json(run.active_skill_json)
        if run.active_skill_json != "{}"
        else None
    )
    skill_specs = skill_tools(run.id)
    candidates = [*knowledge_tools(knowledge_scopes), *workspace_specs, *skill_specs]
    raw_checkpoint = json.loads(run.tool_checkpoint_json or "{}")
    if raw_checkpoint:
        checkpoint = _Checkpoint.model_validate(raw_checkpoint)
        return ChatToolSession(
            _checkpoint_registry(
                checkpoint,
                candidates,
            ),
            ToolLoopState.from_dict(checkpoint.state),
            checkpoint.tool_policy,
            frozenset(checkpoint.required_first_tool_names),
            checkpoint.max_rounds,
            checkpoint.max_tool_calls,
            checkpoint.max_output_tokens,
            checkpoint.max_tool_result_tokens,
            checkpoint.max_context_tokens,
            True,
        )

    catalog_message = catalog_system_message(
        catalog,
        context_window=profile.context_window or 200_000,
    )
    tool_allowlist = frozenset(
        skill_tool_allowlist(
            {spec.name for spec in candidates},
            active_skill,
            catalog,
        )
    )
    prepared = prepare_chat_context(
        session,
        knowledge_scopes=knowledge_scopes,
        conversation=conversation,
        profile=profile,
        current_content=user_message.content,
        current_message_id=user_message.id,
        thinking_effort=run.thinking_effort,
        folder_ids=folder_ids,
        knowledge_required=knowledge_required,
        workspace_paths=workspace_paths,
        extra_tools=tuple([*workspace_specs, *skill_specs]),
        skill_catalog_message=catalog_message["content"] if catalog_message else "",
        active_skill_message=(
            activation_system_message(
                active_skill,
                load_skill_content(session, active_skill.skill.sha256),
            )["content"]
            if active_skill
            else ""
        ),
        tool_allowlist=tool_allowlist,
    )
    handoff = RunHandoff.model_validate_json(run.context_handoff_json)
    if handoff.source_group_seq != run.context_handoff_group_seq:
        raise RuntimeError("运行 Handoff 边界不一致")
    state = ToolLoopState(
        prepared.messages,
        prefix_hash=stable_prefix_hash(
            prepared.messages,
            prepared.registry.definitions(),
        ),
        group_seq=handoff.source_group_seq,
        active_skill=(active_skill.model_dump(mode="json") if active_skill else None),
        tool_allowlist=list(tool_allowlist),
    )
    max_context_tokens = prepared.limits.input_tokens - prepared.tool_schema_tokens
    max_tool_result_tokens = max(
        0,
        max_context_tokens - serialized_tokens(prepared.messages) - 64,
    )
    return ChatToolSession(
        prepared.registry,
        state,
        prepared.tool_policy,
        (
            prepared.required_first_tool_names
            | frozenset({"invoke_skill"})
            if prepared.required_first_tool_names
            and "invoke_skill" in state.tool_allowlist
            else prepared.required_first_tool_names
        ),
        get_settings().chat_tool_max_rounds,
        run.max_tool_calls,
        prepared.limits.output_tokens,
        max_tool_result_tokens,
        max_context_tokens,
        False,
    )
