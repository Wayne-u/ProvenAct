from __future__ import annotations

import re
from typing import TypeVar

from pydantic import BaseModel, Field, model_validator

from ...core.config import get_settings
from ...ingestion.chunking import truncate_tokens
from ...persistence.database import SessionLocal
from ...persistence.models import Message, ModelProfile, utcnow
from ...runtime.context import context_limits, serialized_tokens
from ..chat.models import ConversationRun, ResearchStep
from ..chat.service import add_event
from ..models.client import ModelClient


class PlanStep(BaseModel):
    key: str
    title: str = Field(min_length=4, max_length=500)
    acceptance_criteria: str = Field(min_length=4, max_length=2000)


class ResearchPlan(BaseModel):
    steps: list[PlanStep] = Field(min_length=2, max_length=6)

    @model_validator(mode="after")
    def sequential_keys(self) -> "ResearchPlan":
        expected = [f"step_{index}" for index in range(1, len(self.steps) + 1)]
        if [step.key for step in self.steps] != expected:
            raise ValueError("研究步骤 key 必须从 step_1 连续编号")
        return self


ModelT = TypeVar("ModelT", bound=BaseModel)


def parse_json_model(content: str, model: type[ModelT], error: str) -> ModelT:
    candidate = re.sub(
        r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE
    )
    try:
        return model.model_validate_json(candidate)
    except ValueError as exc:
        raise RuntimeError(error) from exc


def _prompt(objective: str, max_steps: int) -> str:
    return (
        f"当前日期：{utcnow().date().isoformat()}\n研究目标：{objective}\n\n"
        f"生成 2 至 {max_steps} 个可独立检索证据的研究步骤。"
        "每一步只覆盖一个具体对象、比较维度或验证任务，初始步骤全部可并行执行。"
        "比较综合和跨步骤推理交给总评与 Writer。只输出 JSON："
        '{"steps":[{"key":"step_1","title":"明确任务",'
        '"acceptance_criteria":"可由知识库证据验证的完成条件"}]}。'
    )


async def create_plan(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run:
            return
        profile = session.get(ModelProfile, run.model_profile_id)
        message = session.get(Message, run.user_message_id)
        if not profile or not message:
            raise RuntimeError("研究计划缺少模型或目标")
        objective = message.content
        max_steps = max(2, min(6, run.max_tool_calls // 4))
        fixed_prompt = _prompt("", max_steps)
        fixed_tokens = serialized_tokens(
            [
                {"role": "system", "content": "你是研究 Planner，只输出指定 JSON。"},
                {"role": "user", "content": fixed_prompt},
            ]
        )
        limits = context_limits(profile, "deep", "off", fixed_tokens)
        objective = truncate_tokens(
            objective,
            min(get_settings().research_branch_history_max_tokens, limits.history_tokens),
        )
        run.current_activity = "Planner 正在拆分研究任务"
        session.commit()

    raw, usage = await ModelClient(profile).complete_with_usage(
        [
            {"role": "system", "content": "你是研究 Planner，只输出指定 JSON。"},
            {"role": "user", "content": _prompt(objective, max_steps)},
        ],
        max_tokens=1200,
        thinking_enabled=False,
        thinking_effort="off",
        response_format={"type": "json_object"},
    )
    plan = parse_json_model(raw, ResearchPlan, "Planner 未返回有效研究计划")
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status == "canceling":
            return
        for position, item in enumerate(plan.steps, 1):
            session.add(
                ResearchStep(
                    run_id=run.id,
                    step_key=item.key,
                    position=position,
                    title=item.title.strip(),
                    depends_on_json="[]",
                    acceptance_criteria=item.acceptance_criteria.strip(),
                    status="pending",
                    current_activity="等待并行研究",
                )
            )
        run.input_tokens += usage.get("input_tokens", 0)
        run.output_tokens += usage.get("output_tokens", 0)
        run.reasoning_tokens += usage.get("reasoning_tokens", 0)
        run.stage = "researching"
        run.status = "queued"
        run.current_activity = "研究计划已生成"
        add_event(
            session,
            run.id,
            "plan",
            "研究计划已生成",
            fields=[
                {"label": "研究步骤", "value": [item.title for item in plan.steps]}
            ],
        )
        session.commit()
