from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Callable

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.ingestion.chunking import token_count
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message, ModelProfile, uid

from .pressure import ContextPressure
from .history import (
    GenerationHistoryProjection,
    ProjectedHistoryTurn,
    select_recent_history,
)
from .models import (
    ContextFact,
    ContextGeneration,
    ContextSegment,
    ConversationBranch,
    ModelCallUsage,
)
from .state import CompactionOutput


class ContextCompactionError(RuntimeError):
    pass


class ContextCompactionConflict(ContextCompactionError):
    pass


@dataclass(frozen=True)
class CompactionResult:
    status: str
    before_ratio: float
    after_ratio: float
    generation: int
    trigger_tokens: int
    target_tokens: int


@dataclass(frozen=True)
class CompactionTurn:
    run_id: str
    user: Message
    assistant: Message
    messages: list[dict[str, object]]
    handoff: dict[str, str] | None

    def context_messages(self, *, include_handoff: bool) -> list[dict[str, object]]:
        if not include_handoff or not self.handoff:
            return self.messages
        return [*self.messages[:-1], self.handoff, self.messages[-1]]


def _state_source_ids(value: object) -> set[str]:
    if isinstance(value, dict):
        own = value.get("source_message_ids")
        sources = set(own) if isinstance(own, list) else set()
        for child in value.values():
            sources.update(_state_source_ids(child))
        return sources
    if isinstance(value, list):
        return set().union(*(_state_source_ids(child) for child in value)) if value else set()
    return set()


def apply_compaction(
    conversation_id: str,
    *,
    revision: int,
    generation_id: str,
    eligible: list[CompactionTurn],
    tail: list[CompactionTurn],
    output: CompactionOutput,
    profile: ModelProfile,
    pressure: ContextPressure,
    trigger_tokens: int,
    target_input_tokens: int,
    reason: str,
    usage: dict,
    prefix_hash: str,
    measure_after: Callable[[Session, object, ModelProfile], ContextPressure],
) -> CompactionResult:
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        parent = session.get(ContextGeneration, generation_id)
        if (
            not conversation
            or not parent
            or conversation.context_revision != revision
            or conversation.current_generation_id != generation_id
        ):
            raise ContextCompactionConflict("压缩期间会话上下文已变化")
        allowed_sources = set(
            session.scalars(select(Message.id).where(Message.conversation_id == conversation.id))
        )
        referenced = _state_source_ids(output.current_state.model_dump())
        referenced.update(output.rollup.source_message_ids)
        referenced.update(fact.source_message_id for fact in output.facts if fact.source_message_id)
        if not referenced <= allowed_sources:
            raise ContextCompactionError("压缩结果引用了当前会话之外的消息")
        new_generation_id = uid()
        segment_id = uid()
        previous_fact_ids = json.loads(parent.active_fact_ids_json)
        previous_facts = (
            list(session.scalars(select(ContextFact).where(ContextFact.id.in_(previous_fact_ids))))
            if previous_fact_ids
            else []
        )
        existing_facts = {
            (fact.kind, fact.text, fact.rationale, fact.source_message_id): fact.id
            for fact in previous_facts
        }
        fact_ids = [
            existing_facts.get(
                (fact.kind, fact.text, fact.rationale, fact.source_message_id),
                uid(),
            )
            for fact in output.facts
        ]
        segment = ContextSegment(
            id=segment_id,
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation_id=new_generation_id,
            start_seq=eligible[0].user.seq,
            end_seq=eligible[-1].assistant.seq,
            source_run_ids_json=json.dumps([turn.run_id for turn in eligible]),
            summary_json=output.rollup.model_dump_json(),
            token_count=token_count(output.rollup.model_dump_json()),
        )
        facts = [
            ContextFact(
                id=fact_id,
                conversation_id=conversation.id,
                kind=fact.kind,
                text=fact.text,
                rationale=fact.rationale,
                source_message_id=fact.source_message_id,
                created_generation_id=new_generation_id,
            )
            for fact_id, fact in zip(fact_ids, output.facts, strict=True)
            if fact_id not in existing_facts.values()
        ]
        stable = json.dumps(
            {
                "state": output.current_state.model_dump(exclude_none=True),
                "rollup": output.rollup.model_dump(),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        tail_messages, _tail_tokens = select_recent_history(
            [
                turn.context_messages(include_handoff=index == len(tail) - 1)
                for index, turn in enumerate(tail)
            ]
        )
        if len(tail_messages) != len(tail):
            raise ContextCompactionError("上下文压缩未保留计划中的完整最近轮次")
        projection = GenerationHistoryProjection(
            turns=[
                ProjectedHistoryTurn(run_id=turn.run_id, messages=messages)
                for turn, messages in zip(tail, tail_messages, strict=True)
            ]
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
            id=new_generation_id,
            conversation_id=conversation.id,
            branch_id=conversation.current_branch_id,
            generation=next_generation,
            parent_generation_id=parent.id,
            source_run_id=eligible[-1].run_id,
            source_group_seq=0,
            reason=reason,
            created_seq=eligible[-1].assistant.seq,
            compacted_through_seq=eligible[-1].assistant.seq,
            current_state_json=output.current_state.model_dump_json(exclude_none=True),
            rollup_json=json.dumps([output.rollup.model_dump()], ensure_ascii=False),
            active_fact_ids_json=json.dumps(fact_ids),
            segment_ids_json=json.dumps([*json.loads(parent.segment_ids_json), segment_id]),
            raw_tail_message_ids_json=json.dumps(
                [message.id for turn in tail for message in (turn.user, turn.assistant)]
            ),
            history_projection_json=projection.model_dump_json(),
            stable_prefix_hash=hashlib.sha256(stable.encode("utf-8")).hexdigest(),
            model_profile_id=profile.id,
            before_tokens=pressure.input_tokens,
            after_tokens=0,
            trigger_tokens=trigger_tokens,
            target_tokens=target_input_tokens,
            target_ratio=round(target_input_tokens / pressure.input_budget * 100),
            actual_ratio=0,
            protected_floor=len(tail),
        )
        session.add(generation)
        session.flush()
        session.add(segment)
        session.add_all(facts)
        pending_context = SimpleNamespace(
            id=conversation.id,
            project_id=conversation.project_id,
            current_branch_id=conversation.current_branch_id,
            current_generation_id=generation.id,
        )
        after_pressure = measure_after(session, pending_context, profile)
        after_ratio = after_pressure.ratio
        if after_pressure.input_tokens >= pressure.input_tokens:
            raise ContextCompactionError("上下文压缩没有减少实际请求 token")
        if after_pressure.input_tokens > target_input_tokens:
            raise ContextCompactionError(
                f"上下文压缩后的实际请求超过 {target_input_tokens} token 目标"
            )
        generation.after_tokens = after_pressure.input_tokens
        generation.actual_ratio = round(after_ratio * 100)
        session.add(
            ModelCallUsage(
                conversation_id=conversation.id,
                run_id=f"context-compaction:{generation.id}",
                generation_id=generation.id,
                call_index=1,
                provider=profile.provider,
                model=profile.model,
                purpose="compaction",
                input_tokens=max(0, int(usage.get("input_tokens", 0) or 0)),
                cached_input_tokens=max(0, int(usage.get("cached_input_tokens", 0) or 0)),
                output_tokens=max(0, int(usage.get("output_tokens", 0) or 0)),
                latency_ms=max(0, int(usage.get("latency_ms", 0) or 0)),
                prefix_hash=prefix_hash,
                cold_start_reason="compaction_schema",
            )
        )
        session.flush()
        changed = session.execute(
            update(Conversation)
            .where(
                Conversation.id == conversation.id,
                Conversation.context_revision == revision,
                Conversation.current_generation_id == parent.id,
            )
            .values(
                current_generation_id=generation.id,
                context_revision=revision + 1,
            )
            .execution_options(synchronize_session=False)
        )
        if changed.rowcount != 1:
            session.rollback()
            raise ContextCompactionConflict("压缩提交时会话上下文已变化")
        branch = session.get(ConversationBranch, conversation.current_branch_id)
        if not branch:
            raise ContextCompactionError("当前分支不存在")
        branch.current_generation_id = generation.id
        session.commit()
        return CompactionResult(
            "compacted",
            pressure.ratio,
            after_ratio,
            generation.generation,
            trigger_tokens,
            target_input_tokens,
        )
