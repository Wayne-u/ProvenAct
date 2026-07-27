from __future__ import annotations

import hashlib
import json

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.persistence.models import Conversation, Message, uid
from app.features.chat.context.models import (
    ContextFact,
    ContextGeneration,
    ConversationBranch,
    RunCheckpoint,
)
from app.features.chat.context.state import ContextState, SourceText
from app.features.chat.context.working_set import WorkingSetEvidence, select_working_set
from app.features.chat.context.reconciliation import (
    CODE_REVERT_CORRECTION,
    CONTEXT_REVERT_CORRECTION,
)
from app.features.chat.runs.models import ConversationRun


def _copy_generation_for_correction(
    session: Session,
    conversation: Conversation,
    source: ContextGeneration,
) -> ContextGeneration:
    next_generation = (
        session.scalar(
            select(func.max(ContextGeneration.generation)).where(
                ContextGeneration.conversation_id == conversation.id,
                ContextGeneration.branch_id == conversation.current_branch_id,
            )
        )
        or 0
    ) + 1
    generation = ContextGeneration(
        conversation_id=conversation.id,
        branch_id=conversation.current_branch_id,
        generation=next_generation,
        parent_generation_id=source.id,
        source_run_id=source.source_run_id,
        source_group_seq=source.source_group_seq,
        reason="workspace_correction",
        created_seq=source.created_seq,
        compacted_through_seq=source.compacted_through_seq,
        current_state_json=source.current_state_json,
        rollup_json=source.rollup_json,
        active_fact_ids_json=source.active_fact_ids_json,
        segment_ids_json=source.segment_ids_json,
        anchor_message_ids_json=source.anchor_message_ids_json,
        raw_tail_message_ids_json=source.raw_tail_message_ids_json,
        history_projection_json=source.history_projection_json,
        rules_hash=source.rules_hash,
        tool_schema_hash=source.tool_schema_hash,
        model_profile_id=source.model_profile_id,
        before_tokens=source.before_tokens,
        after_tokens=source.after_tokens,
        trigger_tokens=source.trigger_tokens,
        target_tokens=source.target_tokens,
        target_ratio=source.target_ratio,
        actual_ratio=source.actual_ratio,
        protected_floor=source.protected_floor,
    )
    session.add(generation)
    session.flush()
    revision = conversation.context_revision
    changed = session.execute(
        update(Conversation)
        .where(
            Conversation.id == conversation.id,
            Conversation.context_revision == revision,
            Conversation.current_branch_id == conversation.current_branch_id,
            Conversation.current_generation_id == source.id,
        )
        .values(
            current_generation_id=generation.id,
            context_revision=revision + 1,
        )
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        raise RuntimeError("记录工作区纠正事实时会话上下文已变化")
    branch = session.get(ConversationBranch, conversation.current_branch_id)
    if not branch:
        raise RuntimeError("活动分支不存在")
    branch.current_generation_id = generation.id
    return generation


def record_revert_correction(
    session: Session,
    conversation: Conversation,
    generation: ContextGeneration,
    *,
    mode: str,
    paths: list[str],
) -> ContextGeneration:
    if mode not in {"code", "context"}:
        raise ValueError("纠正事实只适用于 code 或 context 回退")
    if mode == "code":
        generation = _copy_generation_for_correction(session, conversation, generation)
        text = CODE_REVERT_CORRECTION
        rationale = "代码状态已改变，历史上下文不得继续声称回退后的修改仍存在"
    else:
        text = CONTEXT_REVERT_CORRECTION
        rationale = "上下文与工作区可能不一致，禁止复用旧文件内容和验证结论"
    unique_paths = list(dict.fromkeys(paths))
    if unique_paths:
        text += "；受影响路径：" + "、".join(unique_paths)
    correction = SourceText(text=text)
    state = ContextState.model_validate_json(generation.current_state_json)
    state.open_issues.append(correction)
    state.verification.pending.append(correction)
    active = [item.text for item in state.active_files]
    state.active_files = [
        SourceText(text=path)
        for path in select_working_set(
            [*unique_paths, *active],
            WorkingSetEvidence(changed_paths=tuple(unique_paths)),
        )
    ]
    state.workspace_reread_required = bool(unique_paths)
    state.workspace_reread_paths = unique_paths[:5]
    fact = ContextFact(
        id=uid(),
        conversation_id=conversation.id,
        kind="finding",
        text=text,
        rationale=rationale,
        created_generation_id=generation.id,
    )
    fact_ids = [*json.loads(generation.active_fact_ids_json), fact.id]
    generation.current_state_json = state.model_dump_json(exclude_none=True)
    generation.active_fact_ids_json = json.dumps(fact_ids)
    stable = json.dumps(
        {
            "state": state.model_dump(exclude_none=True),
            "rollup": json.loads(generation.rollup_json),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    generation.stable_prefix_hash = hashlib.sha256(stable.encode("utf-8")).hexdigest()
    session.add(fact)
    return generation


def apply_context_rollback(
    session: Session,
    conversation: Conversation,
    checkpoint: RunCheckpoint,
) -> ContextGeneration:
    if checkpoint.branch_id != conversation.current_branch_id:
        raise ValueError("只能回滚当前活动分支上的运行")
    previous_generation_id = conversation.current_generation_id
    source = session.get(ContextGeneration, checkpoint.generation_id)
    if not source or source.conversation_id != conversation.id:
        raise RuntimeError("检查点上下文代不存在")
    suffix_messages = list(
        session.scalars(
            select(Message).where(
                Message.conversation_id == conversation.id,
                Message.branch_id == conversation.current_branch_id,
                Message.seq > checkpoint.message_seq,
            )
        )
    )
    suffix_ids = {message.id for message in suffix_messages}
    suffix_runs = (
        list(
            session.scalars(
                select(ConversationRun).where(
                    ConversationRun.conversation_id == conversation.id,
                    ConversationRun.branch_id == conversation.current_branch_id,
                    ConversationRun.user_message_id.in_(suffix_ids),
                )
            )
        )
        if suffix_ids
        else []
    )
    if suffix_messages:
        inactive = ConversationBranch(
            conversation_id=conversation.id,
            parent_branch_id=conversation.current_branch_id,
            forked_from_checkpoint_id=checkpoint.id,
            head_run_id=conversation.active_head_run_id,
            current_generation_id=conversation.current_generation_id,
            label=f"rollback-after-{checkpoint.message_seq}",
        )
        session.add(inactive)
        session.flush()
        for message in suffix_messages:
            message.branch_id = inactive.id
        for run in suffix_runs:
            run.branch_id = inactive.id

    compacted_through = source.compacted_through_seq or 0
    raw_tail_ids = list(
        session.scalars(
            select(Message.id)
            .where(
                Message.conversation_id == conversation.id,
                Message.branch_id == conversation.current_branch_id,
                Message.seq > compacted_through,
                Message.seq <= checkpoint.message_seq,
            )
            .order_by(Message.seq)
        )
    )
    next_generation = (
        session.scalar(
            select(func.max(ContextGeneration.generation)).where(
                ContextGeneration.conversation_id == conversation.id,
                ContextGeneration.branch_id == conversation.current_branch_id,
            )
        )
        or 0
    ) + 1
    generation = ContextGeneration(
        conversation_id=conversation.id,
        branch_id=conversation.current_branch_id,
        generation=next_generation,
        parent_generation_id=source.id,
        source_run_id=source.source_run_id,
        source_group_seq=source.source_group_seq,
        reason="rollback",
        created_seq=checkpoint.message_seq,
        compacted_through_seq=source.compacted_through_seq,
        current_state_json=source.current_state_json,
        rollup_json=source.rollup_json,
        active_fact_ids_json=source.active_fact_ids_json,
        segment_ids_json=source.segment_ids_json,
        anchor_message_ids_json=source.anchor_message_ids_json,
        raw_tail_message_ids_json=json.dumps(raw_tail_ids),
        history_projection_json=source.history_projection_json,
        stable_prefix_hash=source.stable_prefix_hash,
        rules_hash=source.rules_hash,
        tool_schema_hash=source.tool_schema_hash,
        model_profile_id=checkpoint.model_profile_id,
        before_tokens=source.before_tokens,
        after_tokens=source.after_tokens,
        trigger_tokens=source.trigger_tokens,
        target_tokens=source.target_tokens,
        target_ratio=source.target_ratio,
        actual_ratio=source.actual_ratio,
        protected_floor=source.protected_floor,
    )
    session.add(generation)
    session.flush()
    revision = conversation.context_revision
    changed = session.execute(
        update(Conversation)
        .where(
            Conversation.id == conversation.id,
            Conversation.context_revision == revision,
            Conversation.current_branch_id == checkpoint.branch_id,
            Conversation.current_generation_id == previous_generation_id,
        )
        .values(
            current_generation_id=generation.id,
            active_head_run_id=checkpoint.run_id,
            chat_profile_id=checkpoint.model_profile_id,
            thinking_enabled=checkpoint.thinking_effort != "off",
            thinking_effort=checkpoint.thinking_effort,
            permission_mode=checkpoint.permission_mode,
            context_revision=revision + 1,
        )
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        raise RuntimeError("回滚期间会话上下文已变化")
    branch = session.get(ConversationBranch, conversation.current_branch_id)
    if not branch:
        raise RuntimeError("活动分支不存在")
    branch.head_run_id = checkpoint.run_id
    branch.current_generation_id = generation.id
    return generation
