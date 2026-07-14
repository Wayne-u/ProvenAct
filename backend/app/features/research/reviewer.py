from __future__ import annotations

import json
from datetime import timezone

from pydantic import BaseModel, Field
from sqlalchemy import select

from ...core.config import get_settings
from ...ingestion.chunking import truncate_tokens
from ...persistence.database import SessionLocal
from ...persistence.models import Message, ModelProfile, utcnow
from ...runtime.context import context_limits, serialized_tokens
from ..chat.models import ConversationRun, ResearchStep
from ..chat.service import add_event
from ..models.client import ModelClient
from .planner import parse_json_model

STEP_REVIEW_PROMPT = """你是 Evidence Reviewer，只判断给定研究步骤是否达到验收条件。
不得补充证据中不存在的事实。证据能直接支撑步骤目标时 pass；缺少关键对象、比较维度或来源位置时 needs_more_evidence。
只输出指定 JSON，不要输出 Markdown 或解释文本。
"""

GLOBAL_REVIEW_PROMPT = """你是研究团队的 Global Reviewer，检查全部步骤能否共同回答用户目标。
检查目标覆盖、跨来源冲突、比较结论是否有双方证据，以及必须披露的证据缺口。
不得补充证据外事实。只输出指定 JSON，不要输出 Markdown 或解释文本。
"""


class StepReview(BaseModel):
    verdict: str = Field(pattern=r"^(pass|needs_more_evidence)$")
    summary: str = Field(min_length=2, max_length=3000)
    missing_evidence: list[str] = Field(default_factory=list)


class EvidenceGap(BaseModel):
    step: str = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=2, max_length=2000)


class GlobalReview(BaseModel):
    verdict: str = Field(pattern=r"^(pass|needs_more_evidence)$")
    summary: str = Field(min_length=2, max_length=3000)
    gaps: list[EvidenceGap] = Field(default_factory=list, max_length=3)
    report_constraints: list[str] = Field(default_factory=list, max_length=8)


def _evidence_text(evidence: list[dict]) -> str:
    return "\n".join(
        f"- {item.get('document_name')} | "
        f"{item.get('page') or item.get('section') or item.get('locator')} | "
        f"{item.get('excerpt', '')}"
        for item in evidence
    )


async def review_step(step_id: str) -> None:
    settings = get_settings()
    with SessionLocal() as session:
        step = session.get(ResearchStep, step_id)
        run = session.get(ConversationRun, step.run_id) if step else None
        if not step or not run:
            return
        profile = session.get(ModelProfile, run.model_profile_id)
        objective = session.get(Message, run.user_message_id)
        if not profile or not objective:
            raise RuntimeError("步骤评审缺少必要数据")
        evidence = json.loads(step.evidence_json or "[]")
        history_budget = min(
            settings.research_branch_history_max_tokens,
            context_limits(profile, "deep").history_tokens,
        )
        objective_text = truncate_tokens(objective.content, history_budget // 2)
        result_text = truncate_tokens(
            step.result_json, history_budget - history_budget // 2
        )
        prompt_prefix = (
            f"总体目标：{objective_text}\n研究步骤：{step.title}\n"
            f"验收条件：{step.acceptance_criteria}\n"
            f"Researcher 提交：{result_text}\n\n证据：\n"
        )
        fixed_tokens = serialized_tokens(
            [
                {"role": "system", "content": STEP_REVIEW_PROMPT},
                {"role": "user", "content": prompt_prefix},
            ]
        )
        limits = context_limits(profile, "deep", "off", fixed_tokens)
        evidence_budget = min(
            settings.research_review_evidence_max_tokens,
            max(0, limits.input_tokens - fixed_tokens),
        )
        prompt = (
            prompt_prefix
            + truncate_tokens(_evidence_text(evidence), evidence_budget)
            + '\n\n只输出 JSON：{"verdict":"pass|needs_more_evidence",'
            '"summary":"评审结论","missing_evidence":["具体缺口"]}'
        )

    raw, usage = await ModelClient(profile).complete_with_usage(
        [
            {"role": "system", "content": STEP_REVIEW_PROMPT},
            {"role": "user", "content": prompt},
        ],
        max_tokens=min(settings.research_decision_output_max_tokens, limits.output_tokens),
        thinking_enabled=False,
        thinking_effort="off",
        response_format={"type": "json_object"},
    )
    review = parse_json_model(raw, StepReview, "Step Reviewer 未返回有效评审")
    with SessionLocal() as session:
        step = session.get(ResearchStep, step_id)
        run = session.get(ConversationRun, step.run_id) if step else None
        if not step or not run or run.status == "canceling":
            return
        step.review_round += 1
        step.review_json = review.model_dump_json()
        step.input_tokens += usage.get("input_tokens", 0)
        step.output_tokens += usage.get("output_tokens", 0)
        step.status = "completed" if review.verdict == "pass" else "insufficient"
        step.current_activity = (
            "步骤已通过评审" if review.verdict == "pass" else "步骤存在证据缺口"
        )
        step.finished_at = utcnow()
        run.input_tokens += usage.get("input_tokens", 0)
        run.output_tokens += usage.get("output_tokens", 0)
        run.reasoning_tokens += usage.get("reasoning_tokens", 0)
        run.current_activity = f"{step.title} 评审完成"
        add_event(
            session,
            run.id,
            "review",
            f"{step.title} 评审完成",
            step_id=step.id,
            status="succeeded" if review.verdict == "pass" else "insufficient",
            detail=review.summary,
            fields=[
                {"label": "评审结果", "value": "通过" if review.verdict == "pass" else "需要补证"},
                {"label": "证据缺口", "value": review.missing_evidence},
            ],
        )
        session.commit()


async def global_review(run_id: str) -> None:
    settings = get_settings()
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run:
            return
        profile = session.get(ModelProfile, run.model_profile_id)
        objective = session.get(Message, run.user_message_id)
        steps = list(
            session.scalars(
                select(ResearchStep)
                .where(ResearchStep.run_id == run.id)
                .order_by(ResearchStep.position)
            )
        )
        if not profile or not objective:
            raise RuntimeError("全局评审缺少必要数据")
        history_budget = min(
            settings.research_branch_history_max_tokens,
            context_limits(profile, "deep").history_tokens,
        )
        objective_text = truncate_tokens(objective.content, history_budget // 2)
        coverage = "\n".join(
            f"- {step.step_key} | {step.status} | {step.title} | "
            f"{json.loads(step.result_json or '{}').get('summary', '')} | "
            f"评审={json.loads(step.review_json or '{}').get('summary', '')}"
            for step in steps
        )
        coverage = truncate_tokens(coverage, history_budget - history_budget // 2)
        evidence = [
            item
            for step in steps
            for item in json.loads(step.evidence_json or "[]")
        ]
        prompt_prefix = f"研究目标：{objective_text}\n\n步骤覆盖：\n{coverage}\n\n证据：\n"
        fixed_tokens = serialized_tokens(
            [
                {"role": "system", "content": GLOBAL_REVIEW_PROMPT},
                {"role": "user", "content": prompt_prefix},
            ]
        )
        limits = context_limits(profile, "deep", "off", fixed_tokens)
        evidence_budget = min(
            settings.research_final_evidence_max_tokens,
            max(0, limits.input_tokens - fixed_tokens),
        )
        prompt = (
            prompt_prefix
            + truncate_tokens(_evidence_text(evidence), evidence_budget)
            + "\n\n"
            '只输出 JSON：{"verdict":"pass|needs_more_evidence","summary":"总评",'
            '"gaps":[{"step":"对应步骤","reason":"具体缺口"}],'
            '"report_constraints":["报告必须披露的限制"]}'
        )

    raw, usage = await ModelClient(profile).complete_with_usage(
        [
            {"role": "system", "content": GLOBAL_REVIEW_PROMPT},
            {"role": "user", "content": prompt},
        ],
        max_tokens=min(settings.research_decision_output_max_tokens, limits.output_tokens),
        thinking_enabled=False,
        thinking_effort="off",
        response_format={"type": "json_object"},
    )
    review = parse_json_model(raw, GlobalReview, "Global Reviewer 未返回有效评审")
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status == "canceling":
            return
        steps = list(
            session.scalars(
                select(ResearchStep)
                .where(ResearchStep.run_id == run.id)
                .order_by(ResearchStep.position)
            )
        )
        already_supplemented = any(step.supplemental for step in steps)
        started = run.started_at
        if started and started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        within_time_budget = not started or (
            utcnow() - started
        ).total_seconds() < settings.research_max_minutes * 60
        should_supplement = (
            review.verdict == "needs_more_evidence"
            and bool(review.gaps)
            and not already_supplemented
            and settings.research_max_review_rounds > 0
            and run.tool_calls_used < run.max_tool_calls
            and within_time_budget
        )
        if should_supplement:
            position = max((step.position for step in steps), default=0)
            for offset, gap in enumerate(review.gaps, 1):
                session.add(
                    ResearchStep(
                        run_id=run.id,
                        step_key=f"supplement_{offset}",
                        position=position + offset,
                        title=f"补证：{gap.step}",
                        acceptance_criteria=gap.reason,
                        supplemental=True,
                        status="pending",
                        current_activity="等待补证",
                    )
                )
            run.stage = "supplementing"
            run.current_activity = f"Global Reviewer 请求 {len(review.gaps)} 个补证步骤"
        else:
            run.stage = "writing"
            run.current_activity = "Global Reviewer 已完成总评"
        run.report_summary = review.summary
        run.has_evidence_gaps = review.verdict == "needs_more_evidence"
        run.input_tokens += usage.get("input_tokens", 0)
        run.output_tokens += usage.get("output_tokens", 0)
        run.reasoning_tokens += usage.get("reasoning_tokens", 0)
        run.status = "queued"
        add_event(
            session,
            run.id,
            "review",
            "Global Reviewer 已完成总评",
            status="insufficient" if run.has_evidence_gaps else "succeeded",
            detail=review.summary,
            fields=[
                {"label": "证据缺口", "value": [gap.reason for gap in review.gaps]},
                {"label": "报告约束", "value": review.report_constraints},
            ],
        )
        session.commit()
