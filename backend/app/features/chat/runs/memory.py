from __future__ import annotations

from sqlalchemy import update

from app.core.config import get_settings
from app.features.chat.context.memory import (
    ContextTail,
    RunHandoff,
    generate_session_memory,
)
from app.features.chat.context.tail import apply_tail_to_state, tail_token_count
from app.features.models.client import ModelClient
from app.ingestion.chunking import token_count
from app.persistence.database import SessionLocal
from app.persistence.models import ModelProfile
from app.runtime.tools.state import ToolLoopState

from .events import add_event
from .models import ConversationRun


class SessionMemoryConflict(RuntimeError):
    pass


def _incremental_groups(tail: ContextTail, source_group_seq: int):
    return [group for group in tail.groups if group.seq > source_group_seq]


def _increment_tokens(groups) -> int:
    return tail_token_count(ContextTail(groups=groups)) if groups else 0


def _retained_tail(tail: ContextTail, source_group_seq: int) -> ContextTail:
    protected_count = get_settings().chat_tool_compact_protected_groups
    protected_sequences = {group.seq for group in tail.groups[-protected_count:]}
    return ContextTail(
        groups=[
            group
            for group in tail.groups
            if group.seq > source_group_seq or group.seq in protected_sequences
        ]
    )


async def synchronize_run_memory(
    run_id: str,
    client: ModelClient,
    state: ToolLoopState,
    *,
    user_goal: str,
    final_answer: str = "",
    force: bool = False,
    clear_covered_groups: bool = False,
) -> int | None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status in {"canceling", "canceled", "failed"}:
            return None
        previous_json = run.context_handoff_json
        previous = RunHandoff.model_validate_json(previous_json)
        if previous.source_group_seq != run.context_handoff_group_seq:
            raise RuntimeError("运行 Handoff 边界不一致")
        tail = ContextTail.model_validate_json(run.context_tail_json)
        profile = session.get(ModelProfile, run.model_profile_id)
        if not profile:
            raise RuntimeError("Session Memory 缺少模型配置")
        model_output_limit = profile.max_output_tokens or 4_000

    groups = _incremental_groups(tail, previous.source_group_seq)
    settings = get_settings()
    calls = sum(len(group.tool_names) for group in groups)
    should_sync = force or (
        _increment_tokens(groups) >= settings.chat_memory_trigger_tokens
        and calls >= settings.chat_memory_trigger_calls
    )
    if not should_sync or (not groups and not final_answer):
        return None

    handoff = await generate_session_memory(
        client,
        state,
        previous,
        groups,
        user_goal=user_goal,
        final_answer=final_answer,
        max_tokens=min(
            settings.chat_memory_max_output_tokens,
            model_output_limit,
        ),
    )
    handoff_json = handoff.model_dump_json()
    retained = (
        _retained_tail(tail, handoff.source_group_seq)
        if clear_covered_groups
        else tail
    )
    with SessionLocal() as session:
        updated = session.execute(
            update(ConversationRun)
            .where(
                ConversationRun.id == run_id,
                ConversationRun.context_handoff_group_seq
                == previous.source_group_seq,
                ConversationRun.context_handoff_json == previous_json,
                ConversationRun.status.not_in({"canceling", "canceled", "failed"}),
            )
            .values(
                context_handoff_json=handoff_json,
                context_handoff_tokens=token_count(handoff_json),
                context_handoff_group_seq=handoff.source_group_seq,
                context_tail_json=retained.model_dump_json(),
                context_tail_tokens=tail_token_count(retained),
            )
            .execution_options(synchronize_session=False)
        )
        if updated.rowcount != 1:
            session.rollback()
            raise SessionMemoryConflict("Session Memory CAS 提交冲突")
        add_event(
            session,
            run_id,
            "session_memory",
            "Session Memory 已同步",
            detail=(
                f"覆盖至工具组 {handoff.source_group_seq}；"
                f"输入 {len(groups)} 组；保留 Tail {len(retained.groups)} 组。"
            ),
        )
        session.commit()
    if clear_covered_groups:
        apply_tail_to_state(retained, state.groups)
    return tail_token_count(retained)
