from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.context import serialized_tokens, stable_prefix_hash
from app.runtime.tools.context import TOOL_CONTEXT_RESERVE_TOKENS
from app.runtime.tools.contracts import ToolRegistry, ToolSpec
from app.runtime.tools.state import FINAL_ANSWER_STREAM_MARKER, ToolLoopState
from app.runtime.tools.mutations import MutationRecorder
from app.runtime.workspace.paths import Workspace
from app.features.tools.knowledge import KnowledgeScope, knowledge_tools
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.tools.web_search import network_tools
from app.features.network.runtime import parse_run_network_snapshot
from app.features.chat.context.budget import prepare_chat_context
from app.features.chat.context.working_set import inherited_resource_versions
from app.features.chat.attachments import message_attachments, prompt_content
from app.features.chat.context.models import ModelCallUsage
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
from app.features.chat.runs.models import ConversationRun, RunEvent
from app.features.projects.instructions import (
    ProjectInstructionsSnapshot,
    project_instructions_message,
)

from .context_epoch import persist_active_context
from .context_epoch_runner import advance_context_epoch


_PROGRESS_POLICY = (
    "以下是运行界面的动态进度约束，不是新的用户任务。"
    "<runtime_progress_policy>普通读取、局部操作和失败重试只调用工具，assistant content "
    "留空；只有已有工具结果证明一个阶段取得实质成果，或需要转入新的主要阶段时，才用"
    "一句话概括已验证成果和下一阶段。不得把计划、尝试或尚未完成的动作报告成进展。"
    "最终成功、明确阻塞或失败时再完整总结。如果当前响应将不调用工具并作为"
    f"正式最终回答，必须以 {FINAL_ANSWER_STREAM_MARKER} 开头；工具前说明不得包含该标记。"
    "标记只用于运行时路由，不是 XML；不要输出对应闭合标签，也不要把标记写入回答正文。"
    "</runtime_progress_policy>"
)


class _Checkpoint(BaseModel):
    version: Literal[7] = 7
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


def supersede_pending_tool_batch(checkpoint_json: str) -> str:
    checkpoint = _Checkpoint.model_validate_json(checkpoint_json)
    state = ToolLoopState.from_dict(checkpoint.state)
    state.pending_assistant = None
    state.pending_calls = []
    state.pending_approvals = []
    state.pending_occurrences = {}
    state.pending_preflights = {}
    state.pending_finish_reason = ""
    return checkpoint.model_copy(update={"state": state.to_dict()}).model_dump_json()


def _checkpoint_registry(checkpoint: _Checkpoint, candidates: list[ToolSpec]) -> ToolRegistry:
    by_name = {spec.name: spec for spec in candidates}
    missing = set(checkpoint.tool_names) - set(by_name)
    if missing:
        raise RuntimeError(f"审批检查点工具不可恢复：{', '.join(sorted(missing))}")
    return ToolRegistry([by_name[name] for name in checkpoint.tool_names])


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


def loop_state_observer(
    run_id: str,
    client: ModelClient,
    checkpoint_json: Callable[[ToolLoopState], str] | None = None,
):
    async def observe(state: ToolLoopState, _current_tokens: int) -> None:
        persist_active_context(run_id, state)
        persist_loop_metrics(run_id, state)
        await advance_context_epoch(run_id, client, state)
        persist_loop_metrics(run_id, state)
        if checkpoint_json:
            with SessionLocal() as session:
                run = session.get(ConversationRun, run_id)
                if run and run.status not in {"canceling", "canceled"}:
                    run.tool_checkpoint_json = checkpoint_json(state)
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
    project_instructions: ProjectInstructionsSnapshot | None,
    mutation_recorder: MutationRecorder,
) -> ChatToolSession:
    folder_ids = [
        folder_id for scope in knowledge_scopes for folder_id in scope.retrieval_folder_ids
    ]
    workspace_specs = chat_workspace_tools(
        workspace,
        mutation_recorder=mutation_recorder,
        supports_vision=profile.supports_vision,
    )
    network_specs = network_tools(parse_run_network_snapshot(run.network_snapshot_json))
    catalog = SkillCatalogSnapshot.model_validate_json(run.skill_catalog_json)
    active_skill = (
        SkillActivation.model_validate_json(run.active_skill_json)
        if run.active_skill_json != "{}"
        else None
    )
    skill_specs = skill_tools(run.id, workspace)
    candidates = [
        *knowledge_tools(knowledge_scopes),
        *workspace_specs,
        *network_specs,
        *skill_specs,
    ]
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

    catalog_message = (
        None
        if run.skill_catalog_tokens == 0
        else catalog_system_message(
            catalog,
            context_window=profile.context_window or 200_000,
        )
    )
    tool_allowlist = frozenset(
        skill_tool_allowlist(
            {spec.name for spec in candidates},
            catalog,
        )
    )
    prepared = prepare_chat_context(
        session,
        knowledge_scopes=knowledge_scopes,
        conversation=conversation,
        profile=profile,
        current_content=prompt_content(
            user_message.content,
            message_attachments(session, user_message.id),
            run_id=run.id,
            supports_vision=profile.supports_vision,
        ),
        current_message_id=user_message.id,
        folder_ids=folder_ids,
        workspace_root=run.workspace_root,
        knowledge_required=knowledge_required,
        agent_mode=run.agent_mode,
        workspace_paths=workspace_paths,
        extra_tools=tuple([*workspace_specs, *network_specs, *skill_specs]),
        project_instructions_message=project_instructions_message(
            project_instructions
        ),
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
    state = ToolLoopState(
        prepared.messages,
        head_inputs=[{"role": "user", "content": _PROGRESS_POLICY}],
        prefix_hash=stable_prefix_hash(
            prepared.messages,
            prepared.registry.definitions(),
        ),
        active_skill=(active_skill.model_dump(mode="json") if active_skill else None),
        tool_allowlist=list(tool_allowlist),
        skill_load_count=session.scalar(
            select(func.count())
            .select_from(RunEvent)
            .where(
                RunEvent.run_id == run.id,
                RunEvent.event_type == "skill_activated",
            )
        )
        or 0,
        input_limit=prepared.limits.input_tokens,
        tool_schema_tokens=prepared.tool_schema_tokens,
        tool_schema_hash=run.tool_schema_hash,
        resource_versions=inherited_resource_versions(session, run, workspace),
        context_epoch=run.context_epoch,
        lineage_epoch=run.context_epoch,
    )
    max_context_tokens = prepared.limits.input_tokens - prepared.tool_schema_tokens
    max_tool_result_tokens = max(
        0,
        max_context_tokens
        - serialized_tokens(prepared.messages)
        - TOOL_CONTEXT_RESERVE_TOKENS,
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
        get_settings().agent_tool_max_rounds,
        run.max_tool_calls,
        prepared.limits.output_tokens,
        max_tool_result_tokens,
        max_context_tokens,
        False,
    )
