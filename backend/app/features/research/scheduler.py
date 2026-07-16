from __future__ import annotations

import asyncio
import threading
from datetime import timezone

from sqlalchemy import select, update

from ...core.config import get_settings
from ...persistence.database import SessionLocal
from ...persistence.models import Conversation, Message, ModelProfile, utcnow
from ..chat.models import ConversationRun, ResearchStep, ToolExecution
from ..chat.scope import RunScopeSnapshot, validate_persisted_scope
from ..chat.service import add_event
from .planner import create_plan
from .researcher import research_step
from .reviewer import global_review, review_step
from .writer import write_report

TERMINAL_STEP_STATUSES = {"completed", "insufficient"}
_action_lock = threading.Lock()
_active_actions: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Task]] = {}


def cancel_research_action(run_id: str) -> bool:
    with _action_lock:
        active = _active_actions.get(run_id)
    if not active:
        return False
    loop, task = active
    loop.call_soon_threadsafe(task.cancel)
    return True


def _elapsed_minutes(run: ConversationRun) -> float:
    if not run.started_at:
        return 0
    started = run.started_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return (utcnow() - started).total_seconds() / 60


def _mark_canceled(session, run: ConversationRun) -> None:
    run.status = "canceled"
    run.stage = "canceled"
    run.current_activity = "已取消"
    run.finished_at = utcnow()
    assistant = session.get(Message, run.assistant_message_id)
    if assistant:
        assistant.status = "canceled"
    session.execute(
        update(ResearchStep)
        .where(
            ResearchStep.run_id == run.id,
            ResearchStep.status.in_({"running", "reviewing", "reviewing_active"}),
        )
        .values(status="canceled", current_activity="已取消", finished_at=utcnow())
    )
    session.execute(
        update(ToolExecution)
        .where(ToolExecution.run_id == run.id, ToolExecution.status == "running")
        .values(status="canceled", error="运行已取消", finished_at=utcnow())
    )
    add_event(session, run.id, "done", "深度研究已取消", status="canceled")


def _reconcile_cycle(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run:
            return
        if run.status == "canceling":
            _mark_canceled(session, run)
            session.commit()
            return
        steps = list(
            session.scalars(
                select(ResearchStep)
                .where(ResearchStep.run_id == run.id)
                .order_by(ResearchStep.position)
            )
        )
        if steps and all(step.status in TERMINAL_STEP_STATUSES for step in steps):
            run.stage = "global_review"
            run.current_activity = "等待 Global Reviewer"
        else:
            run.current_activity = "等待下一轮并行研究"
        run.status = "queued"
        session.commit()


async def _run_research_cycle(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run:
            return
        steps = list(
            session.scalars(
                select(ResearchStep)
                .where(ResearchStep.run_id == run.id)
                .order_by(ResearchStep.position)
            )
        )
        reviewing = [step for step in steps if step.status == "reviewing"]
        if reviewing:
            selected = reviewing[: run.max_parallel_agents]
            for step in selected:
                step.status = "reviewing_active"
                step.current_activity = "正在评审"
            action = "review"
            allowances: list[int] = []
        else:
            candidates = [step for step in steps if step.status == "pending"]
            reserve = run.max_tool_calls // 7 if run.stage == "researching" else 0
            phase_limit = run.max_tool_calls - reserve
            remaining = max(0, phase_limit - run.tool_calls_used)
            if candidates and remaining == 0:
                for step in candidates:
                    step.status = "insufficient"
                    step.current_activity = "证据工具预算已用完"
                    step.finished_at = utcnow()
                    step.review_json = '{"summary":"证据工具预算已用完"}'
                session.commit()
                _reconcile_cycle(run_id)
                return
            selected = candidates[: min(run.max_parallel_agents, remaining)]
            if not selected:
                session.commit()
                _reconcile_cycle(run_id)
                return
            base, extra = divmod(remaining, len(candidates))
            branch_limit = 4 if run.stage == "supplementing" else 8
            allowances = [
                min(branch_limit, base + int(index < extra)) for index in range(len(selected))
            ]
            for step in selected:
                step.status = "running"
                step.current_activity = "Researcher 正在研究"
            action = "research"
        run.current_activity = f"并行执行 {len(selected)} 个 Agent 动作"
        add_event(
            session,
            run.id,
            "stage",
            run.current_activity,
            status="running",
            fields=[
                {"label": "并行数量", "value": str(len(selected))},
                {"label": "并发上限", "value": str(run.max_parallel_agents)},
            ],
        )
        step_ids = [step.id for step in selected]
        session.commit()

    if action == "review":
        results = await asyncio.gather(
            *(review_step(step_id) for step_id in step_ids), return_exceptions=True
        )
    else:
        results = await asyncio.gather(
            *(
                research_step(step_id, allowance)
                for step_id, allowance in zip(step_ids, allowances, strict=True)
            ),
            return_exceptions=True,
        )
    failures = [result for result in results if isinstance(result, Exception)]
    if failures:
        raise failures[0]
    _reconcile_cycle(run_id)


async def process_research_run(run_id: str) -> None:
    settings = get_settings()
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status != "queued":
            return
        profile = session.get(ModelProfile, run.model_profile_id)
        assistant = session.get(Message, run.assistant_message_id)
        conversation = session.get(Conversation, run.conversation_id)
        if (
            not profile
            or profile.kind != "chat"
            or not profile.is_enabled
            or not assistant
            or not conversation
        ):
            raise RuntimeError("深度研究缺少模型或助手消息")
        scope = RunScopeSnapshot.model_validate_json(run.scope_json)
        validate_persisted_scope(
            session,
            conversation.project_id,
            scope,
            run.workspace_root,
        )
        run.status = "running"
        run.started_at = run.started_at or utcnow()
        assistant.status = "running"
        if run.stage == "queued":
            run.stage = "planning"
        stage = run.stage
        if _elapsed_minutes(run) >= settings.research_max_minutes:
            run.stage = "global_review"
            run.current_activity = "研究时间预算已用完，进入总评"
            stage = run.stage
        session.commit()

    actions = {
        "planning": create_plan,
        "researching": _run_research_cycle,
        "supplementing": _run_research_cycle,
        "global_review": global_review,
        "writing": write_report,
    }
    action = actions.get(stage)
    if not action:
        raise RuntimeError(f"未知深度研究阶段：{stage}")
    task = asyncio.create_task(action(run_id))
    with _action_lock:
        _active_actions[run_id] = (asyncio.get_running_loop(), task)
    try:
        with SessionLocal() as session:
            current = session.get(ConversationRun, run_id)
            if current and current.status == "canceling":
                task.cancel()
        await task
    except asyncio.CancelledError:
        pass
    finally:
        with _action_lock:
            if _active_actions.get(run_id, (None, None))[1] is task:
                _active_actions.pop(run_id, None)

    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if run and run.status == "canceling":
            _mark_canceled(session, run)
            session.commit()
