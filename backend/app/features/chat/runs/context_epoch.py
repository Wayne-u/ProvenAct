from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.features.chat.context.compaction import (
    COMPACTION_SERIALIZATION_RESERVE_TOKENS,
    MIN_COMPACTION_OUTPUT_TOKENS,
    compaction_watermarks,
)
from app.features.chat.context.compaction_commit import (
    ContextCompactionConflict,
    ContextCompactionError,
    state_source_ids,
)
from app.features.chat.context.compaction_prompt import (
    compaction_messages_from_dialogue,
    compaction_tool,
    parse_compaction_decision,
)
from app.features.chat.context.history import (
    GenerationHistoryProjection,
)
from app.features.chat.context.models import (
    ContextFact,
    ContextGeneration,
    ContextSegment,
    ConversationBranch,
)
from app.features.chat.context.working_set import (
    WorkingSetEvidence,
    collect_working_set_evidence,
)
from app.features.chat.context.tail import ExecutionRef, tail_from_state, tail_token_count
from app.features.chat.prompts import (
    is_semantic_context_message,
    semantic_context_messages,
)
from app.features.models.client import ModelClient
from app.ingestion.chunking import token_count
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message, ModelProfile, uid
from app.runtime.context import serialized_tokens, stable_prefix_hash
from app.runtime.tools.state import ToolLoopState
from app.runtime.usage import add_model_usage

from .events import add_event
from .models import ConversationRun, ToolExecution


@dataclass(frozen=True)
class ContextEpochResult:
    generation: int
    context_epoch: int
    before_tokens: int
    after_tokens: int
    trigger_tokens: int
    target_tokens: int
    source_group_seq: int


@dataclass(frozen=True)
class _EpochPlan:
    run_id: str
    conversation_id: str
    branch_id: str
    parent_generation_id: str
    revision: int
    context_epoch: int
    source_group_seq: int
    user_message_id: str
    assistant_message_id: str
    user_seq: int
    assistant_seq: int
    raw_message_ids: list[str]
    generation: ContextGeneration
    facts: list[ContextFact]
    profile_id: str
    tail_groups: list[dict[str, Any]]
    fixed_messages: list[dict[str, Any]]
    dialogue: list[dict[str, Any]]
    current_user: dict[str, Any]
    before_tokens: int
    trigger_tokens: int
    target_tokens: int
    target_output_tokens: int
    working_set_evidence: WorkingSetEvidence


def _group_messages(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        message
        for group in groups
        for message in (
            group["assistant"],
            *group["results"],
            *(group.get("internal_messages") or []),
        )
    ]


def active_context_tokens(state: ToolLoopState) -> int:
    return (
        serialized_tokens([*state.initial_messages, *_group_messages(state.groups)])
        + state.tool_schema_tokens
    )


def _split_groups(
    groups: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    budget = get_settings().agent_context_compaction_recent_raw_tokens
    used = 0
    start = len(groups)
    for index in range(len(groups) - 1, -1, -1):
        group_tokens = serialized_tokens(_group_messages([groups[index]]))
        if used + group_tokens > budget:
            break
        start = index
        used += group_tokens
    return groups[:start], groups[start:]


def _epoch_messages(
    initial: list[dict[str, Any]],
    eligible: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    if not initial or initial[-1].get("role") != "user":
        raise ContextCompactionError("活动 L3 缺少当前用户消息边界")
    current_user = dict(initial[-1])
    fixed = []
    dialogue = []
    for message in initial[:-1]:
        if is_semantic_context_message(message):
            continue
        if message.get("role") == "system":
            fixed.append(dict(message))
        else:
            dialogue.append(dict(message))
    existing = {str(message.get("content") or "") for message in fixed}
    for group in eligible:
        for message in group.get("internal_messages") or []:
            content = str(message.get("content") or "")
            if content and content not in existing:
                fixed.append({"role": "system", "content": content})
                existing.add(content)
    dialogue.append(current_user)
    dialogue.extend(_group_messages(eligible))
    return fixed, dialogue, current_user


def _execution_refs(session, run_id: str) -> dict[str, ExecutionRef]:
    refs = {}
    for execution in session.scalars(
        select(ToolExecution).where(ToolExecution.run_id == run_id)
    ):
        result = json.loads(execution.result_json or "{}")
        refs[execution.call_id] = ExecutionRef(
            execution.id,
            bool(result.get("artifact_path")),
        )
    return refs


def persist_active_context(run_id: str, state: ToolLoopState) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status in {"canceling", "canceled"}:
            return
        tail = tail_from_state(state.groups, _execution_refs(session, run_id))
        run.context_tail_json = tail.model_dump_json()
        run.context_tail_tokens = tail_token_count(tail)
        run.context_used_tokens = active_context_tokens(state)
        session.commit()


def _load_plan(run_id: str, state: ToolLoopState) -> _EpochPlan | None:
    before_tokens = active_context_tokens(state)
    trigger_tokens, target_tokens = compaction_watermarks(state.input_limit)
    if before_tokens < trigger_tokens:
        return None
    eligible, tail = _split_groups(state.groups)
    fixed, dialogue, current_user = _epoch_messages(state.initial_messages, eligible)
    tail_tokens = serialized_tokens(_group_messages(tail))
    fixed_tokens = (
        serialized_tokens([*fixed, current_user])
        + state.tool_schema_tokens
    )
    available_output = (
        target_tokens
        - fixed_tokens
        - tail_tokens
        - COMPACTION_SERIALIZATION_RESERVE_TOKENS
    )
    while available_output < MIN_COMPACTION_OUTPUT_TOKENS and tail:
        eligible.append(tail.pop(0))
        fixed, dialogue, current_user = _epoch_messages(
            state.initial_messages,
            eligible,
        )
        tail_tokens = serialized_tokens(_group_messages(tail))
        fixed_tokens = (
            serialized_tokens([*fixed, current_user])
            + state.tool_schema_tokens
        )
        available_output = (
            target_tokens
            - fixed_tokens
            - tail_tokens
            - COMPACTION_SERIALIZATION_RESERVE_TOKENS
        )
    if available_output < MIN_COMPACTION_OUTPUT_TOKENS:
        raise ContextCompactionError(
            "固定指令、当前用户消息和最小语义输出无法达到 "
            f"{target_tokens} token 的活动 L3 目标"
        )
    settings = get_settings()
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status != "running":
            return None
        conversation = session.get(Conversation, run.conversation_id)
        generation = session.get(ContextGeneration, run.generation_id)
        profile = session.get(ModelProfile, run.model_profile_id)
        user = session.get(Message, run.user_message_id)
        assistant = session.get(Message, run.assistant_message_id)
        if not conversation or not generation or not profile or not user or not assistant:
            raise ContextCompactionError("活动 L3 的运行上下文不完整")
        if (
            conversation.current_generation_id != generation.id
            or conversation.current_branch_id != run.branch_id
            or run.context_epoch != state.context_epoch
        ):
            raise ContextCompactionConflict("活动 L3 开始前上下文已变化")
        fact_ids = json.loads(generation.active_fact_ids_json)
        facts = (
            list(session.scalars(select(ContextFact).where(ContextFact.id.in_(fact_ids))))
            if fact_ids
            else []
        )
        source_group_seq = max(
            (int(group.get("seq") or 0) for group in eligible),
            default=generation.source_group_seq,
        )
        add_event(
            session,
            run.id,
            "context_compaction_started",
            "正在创建新的上下文 Epoch",
            status="running",
            detail=(
                f"活动输入 {before_tokens} tokens 已达到 {trigger_tokens} token；"
                f"目标 {target_tokens} tokens，保留 {len(tail)} 个最近完整工具组。"
            ),
        )
        run.current_activity = "正在压缩上下文"
        session.commit()
        return _EpochPlan(
            run.id,
            conversation.id,
            run.branch_id,
            generation.id,
            conversation.context_revision,
            run.context_epoch,
            source_group_seq,
            user.id,
            assistant.id,
            user.seq,
            assistant.seq,
            json.loads(generation.raw_tail_message_ids_json),
            generation,
            facts,
            profile.id,
            tail,
            fixed,
            dialogue,
            current_user,
            before_tokens,
            trigger_tokens,
            target_tokens,
            min(settings.agent_context_compaction_max_output_tokens, available_output),
            collect_working_set_evidence(session, [run.id]),
        )


def _fact_records(
    plan: _EpochPlan,
    generation_id: str,
    output,
) -> tuple[list[str], list[ContextFact]]:
    existing = {
        (fact.kind, fact.text, fact.rationale, fact.source_message_id): fact.id
        for fact in plan.facts
    }
    fact_ids = [
        existing.get(
            (fact.kind, fact.text, fact.rationale, fact.source_message_id),
            uid(),
        )
        for fact in output.facts
    ]
    facts = [
        ContextFact(
            id=fact_id,
            conversation_id=plan.conversation_id,
            kind=fact.kind,
            text=fact.text,
            rationale=fact.rationale,
            source_message_id=fact.source_message_id,
            source_run_id=plan.run_id,
            created_generation_id=generation_id,
        )
        for fact_id, fact in zip(fact_ids, output.facts, strict=True)
        if fact_id not in existing.values()
    ]
    return fact_ids, facts


def _commit_epoch(
    plan: _EpochPlan,
    state: ToolLoopState,
    output,
) -> ContextEpochResult:
    state_json = output.current_state.model_dump_json(exclude_none=True)
    rollup_json = json.dumps([output.rollup.model_dump()], ensure_ascii=False)
    facts_json = (
        json.dumps(
            [{"kind": fact.kind, "text": fact.text} for fact in output.facts],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if output.facts
        else ""
    )
    semantic = semantic_context_messages(state_json, rollup_json, facts_json)
    next_initial = [*plan.fixed_messages, *semantic, plan.current_user]
    after_tokens = (
        serialized_tokens([*next_initial, *_group_messages(plan.tail_groups)])
        + state.tool_schema_tokens
    )
    if after_tokens >= plan.before_tokens:
        raise ContextCompactionError("活动 L3 没有减少模型可见 token")
    if after_tokens > plan.target_tokens:
        raise ContextCompactionError(
            f"活动 L3 结果超过 {plan.target_tokens} token 目标"
        )
    referenced = state_source_ids(output.current_state.model_dump())
    referenced.update(output.rollup.source_message_ids)
    referenced.update(fact.source_message_id for fact in output.facts if fact.source_message_id)
    with SessionLocal() as session:
        run = session.get(ConversationRun, plan.run_id)
        conversation = session.get(Conversation, plan.conversation_id)
        parent = session.get(ContextGeneration, plan.parent_generation_id)
        branch = session.get(ConversationBranch, plan.branch_id)
        if (
            not run
            or not conversation
            or not parent
            or not branch
            or run.status != "running"
            or run.generation_id != parent.id
            or run.context_epoch != plan.context_epoch
            or conversation.context_revision != plan.revision
            or conversation.current_generation_id != parent.id
        ):
            raise ContextCompactionConflict("活动 L3 提交时上下文已变化")
        allowed_sources = set(
            session.scalars(
                select(Message.id).where(Message.conversation_id == plan.conversation_id)
            )
        )
        if not referenced <= allowed_sources:
            raise ContextCompactionError("活动 L3 引用了当前会话之外的消息")
        generation_id = uid()
        segment_id = uid()
        fact_ids, facts = _fact_records(plan, generation_id, output)
        next_generation = (
            session.scalar(
                select(func.max(ContextGeneration.generation)).where(
                    ContextGeneration.conversation_id == plan.conversation_id,
                    ContextGeneration.branch_id == plan.branch_id,
                )
            )
            or 0
        ) + 1
        stable = json.dumps(
            {
                "state": output.current_state.model_dump(exclude_none=True),
                "rollup": output.rollup.model_dump(),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        generation = ContextGeneration(
            id=generation_id,
            conversation_id=plan.conversation_id,
            branch_id=plan.branch_id,
            generation=next_generation,
            parent_generation_id=parent.id,
            source_run_id=plan.run_id,
            source_group_seq=plan.source_group_seq,
            reason="active_pressure",
            created_seq=plan.user_seq,
            compacted_through_seq=plan.user_seq - 1,
            current_state_json=state_json,
            rollup_json=rollup_json,
            active_fact_ids_json=json.dumps(fact_ids),
            segment_ids_json=json.dumps(
                [*json.loads(parent.segment_ids_json), segment_id]
            ),
            raw_tail_message_ids_json=json.dumps(
                [plan.user_message_id, plan.assistant_message_id]
            ),
            history_projection_json=GenerationHistoryProjection().model_dump_json(),
            stable_prefix_hash=hashlib.sha256(stable.encode("utf-8")).hexdigest(),
            tool_schema_hash=state.tool_schema_hash,
            model_profile_id=plan.profile_id,
            before_tokens=plan.before_tokens,
            after_tokens=after_tokens,
            trigger_tokens=plan.trigger_tokens,
            target_tokens=plan.target_tokens,
            target_ratio=round(plan.target_tokens / state.input_limit * 100),
            actual_ratio=round(after_tokens / state.input_limit * 100),
            protected_floor=len(plan.tail_groups),
        )
        segment = ContextSegment(
            id=segment_id,
            conversation_id=plan.conversation_id,
            branch_id=plan.branch_id,
            generation_id=generation_id,
            start_seq=plan.user_seq,
            end_seq=plan.assistant_seq,
            source_run_ids_json=json.dumps([plan.run_id]),
            summary_json=output.rollup.model_dump_json(),
            token_count=token_count(output.rollup.model_dump_json()),
        )
        session.add(generation)
        session.flush()
        session.add_all([segment, *facts])
        session.flush()
        changed = session.execute(
            update(Conversation)
            .where(
                Conversation.id == plan.conversation_id,
                Conversation.context_revision == plan.revision,
                Conversation.current_generation_id == parent.id,
            )
            .values(
                current_generation_id=generation.id,
                context_revision=plan.revision + 1,
            )
            .execution_options(synchronize_session=False)
        )
        run_changed = session.execute(
            update(ConversationRun)
            .where(
                ConversationRun.id == plan.run_id,
                ConversationRun.status == "running",
                ConversationRun.generation_id == parent.id,
                ConversationRun.context_epoch == plan.context_epoch,
            )
            .values(
                generation_id=generation.id,
                context_epoch=plan.context_epoch + 1,
                context_used_tokens=after_tokens,
                context_tail_json=tail_from_state(
                    plan.tail_groups,
                    _execution_refs(session, plan.run_id),
                ).model_dump_json(),
                context_tail_tokens=serialized_tokens(
                    _group_messages(plan.tail_groups)
                ),
                current_activity="模型正在判断是否需要工具",
            )
            .execution_options(synchronize_session=False)
        )
        if changed.rowcount != 1 or run_changed.rowcount != 1:
            session.rollback()
            raise ContextCompactionConflict("活动 L3 指针切换发生冲突")
        branch.current_generation_id = generation.id
        add_event(
            session,
            plan.run_id,
            "context_compaction_finished",
            f"上下文 Epoch {plan.context_epoch + 1} 已创建",
            detail=(
                f"模型可见输入 {plan.before_tokens} -> {after_tokens} tokens；"
                f"触发线 {plan.trigger_tokens}，目标线 {plan.target_tokens}；"
                f"压缩至工具组 {plan.source_group_seq}，"
                f"保留 {len(plan.tail_groups)} 个完整原始组。"
            ),
            fields=[
                {"label": "Context epoch", "value": str(plan.context_epoch + 1)},
                {
                    "label": "输入 token",
                    "value": f"{plan.before_tokens} -> {after_tokens}",
                },
            ],
        )
        session.commit()
    state.initial_messages = next_initial
    state.groups[:] = plan.tail_groups
    state.context_epoch = plan.context_epoch + 1
    previously_accessed = set(plan.working_set_evidence.recent_paths)
    state.epoch_resume_paths = [
        item.text
        for item in output.current_state.active_files
        if item.text not in previously_accessed
    ]
    state.prefix_hash = ""
    return ContextEpochResult(
        next_generation,
        state.context_epoch,
        plan.before_tokens,
        after_tokens,
        plan.trigger_tokens,
        plan.target_tokens,
        plan.source_group_seq,
    )


def _record_failure(run_id: str, error: Exception) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status != "running":
            return
        run.current_activity = "上下文压缩失败"
        add_event(
            session,
            run.id,
            "context_compaction_failed",
            "上下文 Epoch 创建失败",
            status="failed",
            detail=str(error),
        )
        session.commit()


async def advance_context_epoch(
    run_id: str,
    client: ModelClient,
    state: ToolLoopState,
) -> ContextEpochResult | None:
    try:
        plan = _load_plan(run_id, state)
    except Exception as exc:
        _record_failure(run_id, exc)
        raise
    if not plan:
        return None
    tool = compaction_tool()
    messages = compaction_messages_from_dialogue(
        plan.generation,
        [
            {
                "run_id": plan.run_id,
                "user_message_id": plan.user_message_id,
                "assistant_message_id": plan.assistant_message_id,
                "raw_message_ids": plan.raw_message_ids,
                "messages": plan.dialogue,
            }
        ],
        plan.facts,
    )
    try:
        decision, usage = await client.tool_decision_with_usage(
            messages,
            [tool],
            max_tokens=plan.target_output_tokens,
            thinking_effort="off",
            tool_choice="required",
        )
        add_model_usage(state, usage)
        state.call_usages.append(
            {
                **usage,
                "purpose": "compaction",
                "prefix_hash": stable_prefix_hash(messages, [tool]),
            }
        )
        output = parse_compaction_decision(decision, plan.working_set_evidence)
        return _commit_epoch(plan, state, output)
    except Exception as exc:
        _record_failure(run_id, exc)
        raise
