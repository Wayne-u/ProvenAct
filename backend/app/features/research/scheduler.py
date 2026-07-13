from __future__ import annotations

import asyncio
from datetime import timezone

from sqlalchemy import select

from ...config import get_settings
from ...database import SessionLocal
from ...models import Message, ModelProfile, utcnow
from ..chat.models import ConversationRun, ResearchStep
from ..chat.service import add_event
from .planner import create_plan
from .researcher import research_step
from .reviewer import global_review, review_step
from .writer import write_report


TERMINAL_STEP_STATUSES = {"completed", "insufficient"}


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
                step.current_activity = "Step Reviewer 正在评审"
            action = "review"
            allowances: list[int] = []
        else:
            candidates = [step for step in steps if step.status == "pending"]
            remaining = max(0, run.max_tool_calls - run.tool_calls_used)
            if candidates and remaining == 0:
                for step in candidates:
                    step.status = "insufficient"
                    step.current_activity = "知识工具预算已用完"
                    step.finished_at = utcnow()
                    step.review_json = '{"summary":"知识工具预算已用完"}'
                session.commit()
                _reconcile_cycle(run_id)
                return
            selected = candidates[: min(run.max_parallel_agents, remaining)]
            if not selected:
                session.commit()
                _reconcile_cycle(run_id)
                return
            base, extra = divmod(remaining, len(candidates))
            allowances = [base + int(index < extra) for index in range(len(selected))]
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
        if not profile or not assistant:
            raise RuntimeError("深度研究缺少模型或助手消息")
        if profile.is_local:
            run.max_parallel_agents = 1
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

    if stage == "planning":
        await create_plan(run_id)
    elif stage in {"researching", "supplementing"}:
        await _run_research_cycle(run_id)
    elif stage == "global_review":
        await global_review(run_id)
    elif stage == "writing":
        await write_report(run_id)
    else:
        raise RuntimeError(f"未知深度研究阶段：{stage}")

    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if run and run.status == "canceling":
            _mark_canceled(session, run)
            session.commit()
