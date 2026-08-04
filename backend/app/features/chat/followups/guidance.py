from __future__ import annotations

from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.features.chat.attachments import prompt_content
from app.features.chat.followups.models import ConversationFollowUp
from app.features.chat.followups.service import followup_attachments
from app.features.chat.runs.events import add_event
from app.features.chat.runs.models import ConversationRun
from app.features.tasks.model_updates import (
    acknowledge_task_notifications,
    task_boundary_inputs,
)
from app.persistence.database import SessionLocal
from app.persistence.models import ModelProfile, utcnow
from app.runtime.tools.state import BoundaryUpdate, ToolLoopState


def requeue_pending_guidance(session: Session, run_id: str) -> None:
    session.execute(
        update(ConversationFollowUp)
        .where(
            ConversationFollowUp.mode == "steer",
            ConversationFollowUp.status == "pending",
            ConversationFollowUp.target_run_id == run_id,
        )
        .values(
            mode="queue",
            status="editing",
            target_run_id=None,
            target_generation_id=None,
            updated_at=utcnow(),
        )
    )


def recover_orphaned_guidance(session: Session) -> None:
    terminal_runs = select(ConversationRun.id).where(
        ConversationRun.status.in_({"canceled", "succeeded", "failed"})
    )
    session.execute(
        update(ConversationFollowUp)
        .where(
            ConversationFollowUp.mode.in_({"queue", "steer"}),
            ConversationFollowUp.status == "pending",
            ConversationFollowUp.target_run_id.in_(terminal_runs),
        )
        .values(
            mode="queue",
            status="editing",
            target_run_id=None,
            target_generation_id=None,
            updated_at=utcnow(),
        )
    )


def _guidance_items(session: Session, run: ConversationRun) -> list[ConversationFollowUp]:
    return list(
        session.scalars(
            select(ConversationFollowUp)
            .where(
                ConversationFollowUp.mode == "steer",
                ConversationFollowUp.status == "pending",
                ConversationFollowUp.target_run_id == run.id,
                ConversationFollowUp.target_generation_id == run.generation_id,
            )
            .order_by(ConversationFollowUp.queue_position)
        )
    )


def has_pending_guidance(session: Session, run: ConversationRun) -> bool:
    return bool(
        session.scalar(
            select(ConversationFollowUp.id)
            .where(
                ConversationFollowUp.mode == "steer",
                ConversationFollowUp.status == "pending",
                ConversationFollowUp.target_run_id == run.id,
                ConversationFollowUp.target_generation_id == run.generation_id,
            )
            .limit(1)
        )
    )


def _label_content(content: str | list[dict[str, object]]) -> str | list[dict[str, object]]:
    label = (
        "请把下列新要求立即纳入当前工作。下一次响应必须自然说明调整后的工作范围"
        "或方向，使用户能看出要求已被采纳。需要继续工作时，必须在同一次响应中调用"
        "工具；不需要继续时直接给出正式答复。不要输出独立的状态标题，也不得留空或"
        "只给阶段说明后留到下一轮决定。"
    )
    if isinstance(content, str):
        return f"{label}\n\n{content}"
    blocks = [dict(block) for block in content]
    first = blocks[0]
    first["text"] = f"{label}\n\n{first.get('text') or ''}"
    return blocks


async def run_boundary_inputs(
    run_id: str,
    state: ToolLoopState,
) -> BoundaryUpdate:
    messages: list[dict[str, Any]] = []
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run:
            return BoundaryUpdate([])
        profile = session.get(ModelProfile, run.model_profile_id)
        items = _guidance_items(session, run)
        for item in (entry for entry in items if entry.id not in state.guidance_ids):
            content = prompt_content(
                item.content,
                followup_attachments(session, item.id),
                run_id=run.id,
                supports_vision=bool(profile and profile.supports_vision),
            )
            messages.append({"role": "user", "content": _label_content(content)})
            state.guidance_ids.append(item.id)
        if messages:
            state.round_index = 0
            state.guidance_response_pending = True
        pending_ids = [item.id for item in items]
    task_batch = await task_boundary_inputs(run_id, state)
    messages.extend(task_batch.messages)

    async def acknowledge() -> None:
        if pending_ids:
            with SessionLocal() as session:
                consumed = list(
                    session.scalars(
                        select(ConversationFollowUp).where(
                            ConversationFollowUp.id.in_(pending_ids),
                            ConversationFollowUp.status == "pending",
                        )
                    )
                )
                now = utcnow()
                session.execute(
                    update(ConversationFollowUp)
                    .where(
                        ConversationFollowUp.id.in_(pending_ids),
                        ConversationFollowUp.status == "pending",
                    )
                    .values(status="consumed", consumed_at=now, updated_at=now)
                )
                for item in consumed:
                    add_event(
                        session,
                        run_id,
                        "guidance_applied",
                        "",
                        detail=item.content[:500],
                    )
                session.commit()
        await acknowledge_task_notifications(
            run_id,
            task_batch.task_ids,
            task_batch.observation_ids,
        )

    has_ack = bool(
        pending_ids or task_batch.task_ids or task_batch.observation_ids
    )
    return BoundaryUpdate(messages, acknowledge if has_ack else None)


def guidance_history_messages(
    session: Session,
    run: ConversationRun,
    *,
    supports_vision: bool,
) -> list[dict[str, Any]]:
    items = list(
        session.scalars(
            select(ConversationFollowUp)
            .where(
                ConversationFollowUp.mode == "steer",
                ConversationFollowUp.status == "consumed",
                ConversationFollowUp.target_run_id == run.id,
            )
            .order_by(ConversationFollowUp.queue_position)
        )
    )
    return [
        {
            "role": "user",
            "content": _label_content(
                prompt_content(
                    item.content,
                    followup_attachments(session, item.id),
                    run_id=run.id,
                    supports_vision=supports_vision,
                )
            ),
        }
        for item in items
    ]
