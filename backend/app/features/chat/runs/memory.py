from __future__ import annotations

import json

import httpx
from openai import APIError
from sqlalchemy import select, update

from app.core.config import get_settings
from app.features.chat.context.memory import (
    ContextTail,
    RunHandoff,
    SessionMemoryError,
    generate_session_memory,
)
from app.features.chat.context.tail import group_failed, tail_token_count
from app.features.models.client import ModelClient
from app.ingestion.chunking import token_count
from app.persistence.database import SessionLocal
from app.runtime.tools.state import ToolLoopState
from app.features.skills.runtime import SkillActivation
from app.features.chat.context.memory import HandoffSkill

from .events import add_event
from .models import ConversationRun, RunEvent


def _incremental_groups(tail: ContextTail, source_group_seq: int):
    return [
        group
        for group in tail.groups
        if group.seq > source_group_seq and group.state == "raw"
    ]


def _increment_tokens(groups) -> int:
    return tail_token_count(ContextTail(groups=groups)) if groups else 0


def _verified_edit_milestone(groups) -> bool:
    changed = False
    for group in groups:
        if group.kind == "file_change" and not group_failed(group):
            changed = True
        elif changed and group.kind == "execution" and not group_failed(group):
            return True
    return False


def _last_rejected_seq(session, run_id: str) -> int | None:
    event = session.scalar(
        select(RunEvent)
        .where(
            RunEvent.run_id == run_id,
            RunEvent.event_type == "session_memory_rejected",
        )
        .order_by(RunEvent.id.desc())
    )
    if not event:
        return None
    fields = json.loads(event.fields_json or "[]")
    return max(
        (
            int(item["value"])
            for item in fields
            if item.get("label") == "工具组" and str(item.get("value") or "").isdigit()
        ),
        default=0,
    )


def _record_rejection(run_id: str, source_group_seq: int, error: Exception) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status in {"canceling", "canceled", "failed"}:
            return
        add_event(
            session,
            run_id,
            "session_memory_rejected",
            "Session Memory 更新已拒绝",
            status="error",
            detail=" ".join(str(error).split())[:500],
            fields=[{"label": "工具组", "value": str(source_group_seq)}],
        )
        session.commit()


async def synchronize_run_memory(
    run_id: str,
    client: ModelClient,
    state: ToolLoopState,
    *,
    user_goal: str,
    final_answer: str = "",
    force: bool = False,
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
        rejected_seq = _last_rejected_seq(session, run_id)

    groups = _incremental_groups(tail, previous.source_group_seq)
    trigger_groups = _incremental_groups(
        tail,
        max(previous.source_group_seq, rejected_seq or 0),
    )
    source_group_seq = max((group.seq for group in groups), default=previous.source_group_seq)
    if force and rejected_seq is not None and rejected_seq >= source_group_seq:
        return None
    settings = get_settings()
    should_sync = force or (
        _increment_tokens(trigger_groups) >= settings.chat_memory_trigger_tokens
        or _verified_edit_milestone(trigger_groups)
    )
    if not should_sync or (not groups and not final_answer):
        return None

    try:
        handoff = await generate_session_memory(
            client,
            state,
            previous,
            groups,
            user_goal=user_goal,
            final_answer=final_answer,
            max_tokens=settings.chat_memory_max_output_tokens,
        )
    except (SessionMemoryError, APIError, httpx.HTTPError) as exc:
        _record_rejection(run_id, source_group_seq, exc)
        return None
    if state.active_skill:
        activation = SkillActivation.model_validate(state.active_skill)
        handoff = handoff.model_copy(
            update={
                "skills_used": [
                    HandoffSkill(
                        name=activation.skill.name,
                        version=activation.skill.version,
                        sha256=activation.skill.sha256,
                        invocation=activation.invocation,
                    )
                ]
            }
        )
    handoff_json = handoff.model_dump_json()
    with SessionLocal() as session:
        updated = session.execute(
            update(ConversationRun)
            .where(
                ConversationRun.id == run_id,
                ConversationRun.context_handoff_group_seq == previous.source_group_seq,
                ConversationRun.context_handoff_json == previous_json,
                ConversationRun.status.not_in({"canceling", "canceled", "failed"}),
            )
            .values(
                context_handoff_json=handoff_json,
                context_handoff_tokens=token_count(handoff_json),
                context_handoff_group_seq=handoff.source_group_seq,
                context_tail_json=tail.model_dump_json(),
                context_tail_tokens=tail_token_count(tail),
            )
            .execution_options(synchronize_session=False)
        )
        if updated.rowcount != 1:
            session.rollback()
            _record_rejection(
                run_id,
                source_group_seq,
                RuntimeError("Session Memory CAS 提交冲突"),
            )
            return None
        add_event(
            session,
            run_id,
            "session_memory",
            "Session Memory 已同步",
            detail=(
                f"覆盖至工具组 {handoff.source_group_seq}；"
                f"输入 {len(groups)} 组；保留 Tail {len(tail.groups)} 组。"
            ),
        )
        session.commit()
    return tail_token_count(tail)
