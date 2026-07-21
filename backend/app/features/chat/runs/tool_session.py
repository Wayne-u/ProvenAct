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
from app.runtime.tools.state import ToolGate, ToolLoopState
from app.runtime.workspace.paths import Workspace
from app.features.tools.knowledge import KnowledgeScope, knowledge_tools
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.chat.context.budget import prepare_chat_context
from app.features.chat.context.memory import RunHandoff
from app.features.chat.context.models import ModelCallUsage
from app.features.chat.context.tail import (
    ExecutionRef,
    apply_tail_to_state,
    microcompact_tail,
    microcompaction_triggered,
    tail_from_state,
    tail_token_count,
)
from app.features.models.client import ModelClient
from app.features.chat.runs.models import ConversationRun
from app.features.chat.runs.models import ToolExecution
from app.features.chat.runs.events import add_event
from app.features.chat.runs.memory import synchronize_run_memory


_MAX_CONSECUTIVE_EDITS_WITHOUT_SHELL = 5
_VERIFICATION_COMMAND_MARKERS = (
    "git diff --check",
    "cmake ",
    "ctest",
    "ninja",
    "msbuild",
    "pytest",
    "unittest",
    "compileall",
    "cargo build",
    "cargo test",
    "go build",
    "go test",
    "npm run build",
    "npm test",
    "pnpm build",
    "pnpm test",
    "yarn build",
    "yarn test",
)


def _is_verification_shell(call: dict[str, Any]) -> bool:
    function = call.get("function") or {}
    try:
        arguments = json.loads(str(function.get("arguments") or "{}"))
    except json.JSONDecodeError:
        return False
    if not isinstance(arguments, dict):
        return False
    command = str(arguments.get("command") or "").casefold()
    return any(marker in command for marker in _VERIFICATION_COMMAND_MARKERS)


def verification_tool_gate(state: ToolLoopState) -> ToolGate | None:
    edits = 0
    for group in state.groups:
        for call in group.get("assistant", {}).get("tool_calls") or []:
            name = str((call.get("function") or {}).get("name") or "")
            if name == "shell" and _is_verification_shell(call):
                edits = 0
            elif name == "edit_file":
                edits += 1
    if edits < _MAX_CONSECUTIVE_EDITS_WITHOUT_SHELL:
        return None
    return ToolGate(
        frozenset({"shell"}),
        (
            "已连续修改多个文件，当前批次必须调用 shell 验证已有修改，不得继续编辑。"
            "尚不能完整构建时执行 git diff --check；能够构建时执行实际 configure、build "
            "或 test。验证完成后下一轮会恢复其他工具。"
        ),
    )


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
    previous = session.scalar(
        select(ModelCallUsage)
        .where(
            ModelCallUsage.conversation_id == run.conversation_id,
            ModelCallUsage.provider == profile.provider,
            ModelCallUsage.model == profile.model,
        )
        .order_by(ModelCallUsage.created_at.desc(), ModelCallUsage.call_index.desc())
    )
    additions = []
    for index, usage in enumerate(state.call_usages, 1):
        if index in existing:
            continue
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
            purpose=str(usage.get("purpose") or "tool_decision"),
            input_tokens=max(0, int(usage.get("input_tokens", 0) or 0)),
            cached_input_tokens=max(0, int(usage.get("cached_input_tokens", 0) or 0)),
            output_tokens=max(0, int(usage.get("output_tokens", 0) or 0)),
            latency_ms=max(0, int(usage.get("latency_ms", 0) or 0)),
            prefix_hash=prefix_hash,
            cold_start_reason=cold_start_reason,
        )
        additions.append(item)
        previous = item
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
    tool_hard_limit: int,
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
        context_tail_limit = max(0, max_context_tokens - fixed_tokens - 64)
        hard_limit = min(tool_hard_limit, context_tail_limit)
        trigger_tokens = min(settings.chat_tool_soft_max_tokens, hard_limit)
        target_tokens = min(settings.chat_tool_compact_target_tokens, hard_limit)
        needs_l1 = microcompaction_triggered(
            tail,
            trigger_tokens=trigger_tokens,
            trigger_calls=settings.chat_tool_compact_trigger_calls,
            recent_protected_groups=settings.chat_tool_compact_protected_groups,
            hard_limit=hard_limit,
        )
        memory_tokens = await synchronize_run_memory(
            run_id,
            client,
            state,
            user_goal=user_goal,
        )
        if needs_l1 and memory_tokens is None:
            memory_tokens = await synchronize_run_memory(
                run_id,
                client,
                state,
                user_goal=user_goal,
                force=True,
            )
        if memory_tokens is not None:
            persist_loop_metrics(run_id, state)
        compacted = microcompact_tail(
            tail,
            trigger_tokens=trigger_tokens,
            trigger_calls=settings.chat_tool_compact_trigger_calls,
            target_tokens=target_tokens,
            recent_protected_groups=settings.chat_tool_compact_protected_groups,
            minimum_savings=settings.chat_tool_compact_min_savings_tokens,
            hard_limit=hard_limit,
        )
        if not compacted.changed:
            return
        apply_tail_to_state(compacted.tail, state.groups)
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            if not run or run.status in {"canceling", "canceled"}:
                return
            run.context_tail_json = compacted.tail.model_dump_json()
            run.context_tail_tokens = compacted.after_tokens
            add_event(
                session,
                run.id,
                "context_compaction",
                "工具上下文已执行 L1 压缩",
                detail=(
                    f"{compacted.before_tokens} -> {compacted.after_tokens} tokens；"
                    f"压缩 {compacted.compacted_groups} 组，"
                    f"保护 {compacted.protected_groups} 组。"
                ),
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
    raw_checkpoint = json.loads(run.tool_checkpoint_json or "{}")
    if raw_checkpoint:
        checkpoint = _Checkpoint.model_validate(raw_checkpoint)
        return ChatToolSession(
            _checkpoint_registry(
                checkpoint,
                [*knowledge_tools(knowledge_scopes), *workspace_specs],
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
        extra_tools=tuple(workspace_specs),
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
    )
    return ChatToolSession(
        prepared.registry,
        state,
        prepared.tool_policy,
        prepared.required_first_tool_names,
        get_settings().chat_tool_max_rounds,
        run.max_tool_calls,
        prepared.limits.output_tokens,
        prepared.limits.tool_hard_tokens,
        prepared.limits.input_tokens - prepared.tool_schema_tokens,
        False,
    )
