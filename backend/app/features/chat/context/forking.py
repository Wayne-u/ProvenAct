from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.persistence.models import Conversation, Message
from app.features.chat.context.models import ContextFact, ContextGeneration, ContextSegment, RunCheckpoint
from app.features.chat.context.store import initialize_conversation_context
from app.features.chat.runs.models import ConversationRun, RunEvent, ToolExecution


def _remap_sources(value: object, message_ids: dict[str, str]) -> object:
    if isinstance(value, list):
        return [_remap_sources(item, message_ids) for item in value]
    if not isinstance(value, dict):
        return value
    mapped = {key: _remap_sources(item, message_ids) for key, item in value.items()}
    if isinstance(value.get("source_message_ids"), list):
        mapped["source_message_ids"] = [
            message_ids[source]
            for source in value["source_message_ids"]
            if source in message_ids
        ]
    return mapped


def fork_from_checkpoint(
    session: Session,
    source_conversation: Conversation,
    checkpoint: RunCheckpoint,
    *,
    workspace_consistent: bool,
) -> Conversation:
    source = session.get(ContextGeneration, checkpoint.generation_id)
    if not source or source.conversation_id != source_conversation.id:
        raise RuntimeError("检查点上下文代不存在")
    conversation = Conversation(
        project_id=source_conversation.project_id,
        title=f"{source_conversation.title} · Fork",
        chat_profile_id=checkpoint.model_profile_id,
        thinking_enabled=checkpoint.thinking_effort != "off",
        thinking_effort=checkpoint.thinking_effort,
        forked_from_conversation_id=source_conversation.id,
        forked_from_checkpoint_id=checkpoint.id,
    )
    session.add(conversation)
    session.flush()
    generation = initialize_conversation_context(session, conversation)

    source_messages = list(
        session.scalars(
            select(Message)
            .where(
                Message.conversation_id == source_conversation.id,
                Message.branch_id == checkpoint.branch_id,
                Message.seq <= checkpoint.message_seq,
            )
            .order_by(Message.seq)
        )
    )
    message_ids: dict[str, str] = {}
    for item in source_messages:
        copied = Message(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            seq=item.seq,
            role=item.role,
            content=item.content,
            citations_json=item.citations_json,
            references_json=item.references_json,
            model_label=item.model_label,
            status=item.status,
            is_context_only=False,
            error=item.error,
        )
        session.add(copied)
        session.flush()
        message_ids[item.id] = copied.id

    source_runs = list(
        session.scalars(
            select(ConversationRun).where(
                ConversationRun.conversation_id == source_conversation.id,
                ConversationRun.branch_id == checkpoint.branch_id,
                ConversationRun.user_message_id.in_(message_ids),
            )
        )
    ) if message_ids else []
    run_ids: dict[str, str] = {}
    for item in source_runs:
        if item.assistant_message_id not in message_ids:
            continue
        copied = ConversationRun(
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=generation.id,
            user_message_id=message_ids[item.user_message_id],
            assistant_message_id=message_ids[item.assistant_message_id],
            status=item.status,
            stage=item.stage,
            model_profile_id=item.model_profile_id,
            thinking_effort=item.thinking_effort,
            scope_json=item.scope_json,
            workspace_root=item.workspace_root,
            shell_policy_json=item.shell_policy_json,
            shell_policy_hash=item.shell_policy_hash,
            max_tool_calls=item.max_tool_calls,
            tool_calls_used=item.tool_calls_used,
            current_activity=item.current_activity,
            input_tokens=item.input_tokens,
            output_tokens=item.output_tokens,
            reasoning_tokens=item.reasoning_tokens,
            cached_input_tokens=item.cached_input_tokens,
            model_calls=item.model_calls,
            peak_input_tokens=item.peak_input_tokens,
            context_tail_json=item.context_tail_json,
            context_tail_tokens=item.context_tail_tokens,
            context_handoff_json=item.context_handoff_json,
            context_handoff_tokens=item.context_handoff_tokens,
            context_handoff_group_seq=item.context_handoff_group_seq,
            tool_checkpoint_json=item.tool_checkpoint_json,
            code_validation_stale=not workspace_consistent,
            error=item.error,
            started_at=item.started_at,
            finished_at=item.finished_at,
        )
        session.add(copied)
        session.flush()
        run_ids[item.id] = copied.id

        execution_ids: dict[str, str] = {}
        for execution in session.scalars(
            select(ToolExecution)
            .where(ToolExecution.run_id == item.id)
            .order_by(ToolExecution.created_at, ToolExecution.id)
        ):
            copied_execution = ToolExecution(
                run_id=copied.id,
                call_id=execution.call_id,
                tool_name=execution.tool_name,
                effect=execution.effect,
                side_effect_started=execution.side_effect_started,
                arguments_json=execution.arguments_json,
                result_json=execution.result_json,
                citations_json=execution.citations_json,
                status=execution.status,
                elapsed_ms=execution.elapsed_ms,
                error=execution.error,
                created_at=execution.created_at,
                finished_at=execution.finished_at,
            )
            session.add(copied_execution)
            session.flush()
            execution_ids[execution.id] = copied_execution.id
        for event in session.scalars(
            select(RunEvent)
            .where(RunEvent.run_id == item.id)
            .order_by(RunEvent.id)
        ):
            session.add(
                RunEvent(
                    run_id=copied.id,
                    event_type=event.event_type,
                    status=event.status,
                    title=event.title,
                    detail=event.detail,
                    tool_execution_id=execution_ids.get(event.tool_execution_id or ""),
                    fields_json=event.fields_json,
                    citations_json=event.citations_json,
                    created_at=event.created_at,
                )
            )

    segment_ids: list[str] = []
    source_segment_ids = json.loads(source.segment_ids_json)
    if source_segment_ids:
        for item in session.scalars(
            select(ContextSegment).where(ContextSegment.id.in_(source_segment_ids))
        ):
            copied = ContextSegment(
                conversation_id=conversation.id,
                branch_id=conversation.current_branch_id,
                generation_id=generation.id,
                start_seq=item.start_seq,
                end_seq=item.end_seq,
                source_run_ids_json=json.dumps(
                    [run_ids.get(run_id, run_id) for run_id in json.loads(item.source_run_ids_json)]
                ),
                summary_json=json.dumps(
                    _remap_sources(json.loads(item.summary_json), message_ids),
                    ensure_ascii=False,
                ),
                token_count=item.token_count,
            )
            session.add(copied)
            session.flush()
            segment_ids.append(copied.id)

    fact_ids: list[str] = []
    source_fact_ids = json.loads(source.active_fact_ids_json)
    if source_fact_ids:
        for item in session.scalars(
            select(ContextFact).where(ContextFact.id.in_(source_fact_ids))
        ):
            copied = ContextFact(
                conversation_id=conversation.id,
                kind=item.kind,
                text=item.text,
                rationale=item.rationale,
                source_message_id=message_ids.get(item.source_message_id or ""),
                source_run_id=run_ids.get(item.source_run_id or ""),
                created_generation_id=generation.id,
            )
            session.add(copied)
            session.flush()
            fact_ids.append(copied.id)

    generation.reason = "fork"
    generation.created_seq = checkpoint.message_seq
    generation.compacted_through_seq = source.compacted_through_seq
    generation.current_state_json = json.dumps(
        _remap_sources(json.loads(source.current_state_json), message_ids),
        ensure_ascii=False,
    )
    generation.rollup_json = json.dumps(
        _remap_sources(json.loads(source.rollup_json), message_ids),
        ensure_ascii=False,
    )
    generation.active_fact_ids_json = json.dumps(fact_ids)
    generation.segment_ids_json = json.dumps(segment_ids)
    generation.anchor_message_ids_json = json.dumps(
        [message_ids[item] for item in json.loads(source.anchor_message_ids_json) if item in message_ids]
    )
    generation.raw_tail_message_ids_json = json.dumps(
        [
            message_ids[item.id]
            for item in source_messages
            if item.seq > (source.compacted_through_seq or 0)
        ]
    )
    generation.stable_prefix_hash = source.stable_prefix_hash
    generation.rules_hash = source.rules_hash
    generation.tool_schema_hash = source.tool_schema_hash
    generation.model_profile_id = checkpoint.model_profile_id
    generation.target_ratio = source.target_ratio
    generation.protected_floor = source.protected_floor
    conversation.active_head_run_id = run_ids.get(checkpoint.run_id)
    conversation.next_message_seq = checkpoint.message_seq + 1
    return conversation
