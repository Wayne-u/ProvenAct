from __future__ import annotations

import re
from typing import TypeVar

from pydantic import BaseModel, Field, model_validator

from ...core.config import get_settings
from ...persistence.database import SessionLocal
from ...persistence.models import Message, ModelProfile
from ...runtime.context import context_limits, serialized_tokens
from ...runtime.usage import add_model_usage
from ..chat.models import ConversationRun, ResearchStep
from ..chat.scope import RunScopeSnapshot
from ..chat.run_events import add_event
from ..models.client import ModelClient
from .scope_context import explicit_comparison_scope_count, research_context


class PlanStep(BaseModel):
    key: str
    title: str = Field(min_length=4, max_length=500)
    acceptance_criteria: str = Field(min_length=4, max_length=2000)


class ResearchPlan(BaseModel):
    steps: list[PlanStep] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def sequential_keys(self) -> "ResearchPlan":
        expected = [f"step_{index}" for index in range(1, len(self.steps) + 1)]
        if [step.key for step in self.steps] != expected:
            raise ValueError("研究步骤 key 必须从 step_1 连续编号")
        return self


ModelT = TypeVar("ModelT", bound=BaseModel)

_DEPENDENT_STEP = re.compile(
    r"(?:\bstep[\s_-]*\d+\b|(?:研究|规划|前述|上述|以上|其他)步骤\s*"
    r"(?:\d+|[一二三四五六])?|前述|上述|以上(?:结果|发现|证据)|"
    r"prior\s+steps?|previous\s+steps?)",
    re.IGNORECASE,
)
_WRITER_TASK = re.compile(
    r"(?:(?:综合|汇总|归纳|对比|比较).{0,12}(?:优缺点|利弊|总体结论|建议)|"
    r"(?:总体|最终)(?:结论|建议|评价|方案)|"
    r"(?:提出|制定|形成).{0,8}(?:总体)?(?:建议|方案|策略)|"
    r"(?:撰写|生成|输出).{0,8}(?:报告|总结)|"
    r"\b(?:synthesize|summari[sz]e)\b.{0,40}\b(?:findings|results|steps)\b|"
    r"\boverall\s+(?:conclusion|recommendation)s?\b)",
    re.IGNORECASE,
)
_COMPARISON_PREFIX = re.compile(
    r"(?:(?:比较|对比|对照)\s*|(?:compare|comparison\s+of)\s+)(.+)",
    re.IGNORECASE,
)
_COMPARISON_OBJECT = re.compile(
    r"(?:^|[，。；;])\s*对\s*(.{1,300}?)\s*(?:进行|作|做)?\s*(?:比较|对比|对照)",
    re.IGNORECASE,
)
_COMPARISON_SUFFIX = re.compile(
    r"^(.{1,300}?)\s*(?:(?:的)?(?:比较|对比|对照)(?:分析|报告)?|"
    r"哪(?:个|种).{0,12}(?:更好|更优|更合适)|孰优孰劣)(?:[，。；;]|$)",
    re.IGNORECASE,
)
_DECLARED_COUNT = re.compile(
    r"(?P<count>[2-9]|两|二|三|四|五|六|七|八|九)\s*种(?:明确)?(?:方法|方案|技术|路径|模型|算法)?"
)
_COMPARISON_END = re.compile(
    r"(?:用于|应用于|的(?:适用性|性能|效果|优缺点|差异|实际表现)|\s+for\s+|\s+in\s+)",
    re.IGNORECASE,
)
_COMPARISON_SEPARATOR = re.compile(
    r"\s*(?:、|/|,|，|;|；|以及|和|与|及|\b(?:vs\.?|versus|and)\b)\s*",
    re.IGNORECASE,
)


def _independent_steps(plan: ResearchPlan) -> list[PlanStep]:
    steps = [
        step
        for step in plan.steps
        if not (_DEPENDENT_STEP.search(f"{step.title}\n{step.acceptance_criteria}"))
        and not (_WRITER_TASK.search(f"{step.title}\n{step.acceptance_criteria}"))
    ]
    if not steps:
        raise RuntimeError("Planner 只生成了依赖前序结果或属于 Writer 的任务")
    return steps


def _required_comparison_steps(
    objective: str, scope: RunScopeSnapshot | None = None
) -> int:
    match = (
        _COMPARISON_OBJECT.search(objective)
        or _COMPARISON_PREFIX.search(objective)
        or _COMPARISON_SUFFIX.search(objective)
    )
    versus = re.search(r"\b(?:vs\.?|versus)\b", objective, re.IGNORECASE)
    if match:
        subject = _COMPARISON_END.split(match.group(1), maxsplit=1)[0].strip(" ：:")
    elif versus:
        subject = objective
    else:
        subject = ""
    items = [item for item in _COMPARISON_SEPARATOR.split(subject) if item]
    textual_count = len(items) if len(items) >= 2 else 1
    declared = _DECLARED_COUNT.search(objective)
    declared_count = 1
    if declared:
        value = declared.group("count")
        declared_count = int(value) if value.isdigit() else {
            "两": 2,
            "二": 2,
            "三": 3,
            "四": 4,
            "五": 5,
            "六": 6,
            "七": 7,
            "八": 8,
            "九": 9,
        }[value]
    scoped_count = explicit_comparison_scope_count(scope) if scope else 0
    return min(3, max(textual_count, declared_count, scoped_count))


def parse_json_model(
    content: str,
    model: type[ModelT],
    error: str,
    usage: dict | None = None,
) -> ModelT:
    candidate = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
    try:
        return model.model_validate_json(candidate)
    except ValueError as exc:
        usage = usage or {}
        detail = " ".join(str(exc).split())[:600]
        raise RuntimeError(
            f"{error}（finish_reason={usage.get('finish_reason') or 'unknown'}, "
            f"output_tokens={usage.get('output_tokens', 0)}, "
            f"content_chars={len(content)}）：{detail}"
        ) from exc


def _prompt(objective: str, max_steps: int, required_steps: int = 1) -> str:
    comparison_rule = (
        f"该目标明确比较多个对象，必须生成 {required_steps} 个使用不同检索表达或资料范围的独立步骤，以便并行取证。"
        if required_steps > 1
        else ""
    )
    return (
        f"研究目标：{objective}\n\n"
        f"根据目标复杂度，生成 1 至 {max_steps} 个可独立检索证据的研究步骤。"
        "只使用满足任务要求所需的最少步骤，不要为接近上限而拆分或凑数。"
        "研究对象可以是任意主题、产品、事件、方法、数据或文档，不得默认它是论文。"
        "只依据用户明确表达的目标规划；不得自行展开、解释或改写未定义的缩写，"
        "领域不明时保留用户原词并使用中性验收条件，不得虚构含义、应用场景、数据集或评估指标。"
        "只有用户目标本身要求确认术语含义时，才创建术语确认步骤。"
        "步骤数量由独立检索路径决定；除明确的多对象比较任务外，不得按对象名称或验收维度机械拆分。"
        + comparison_rule
        + "常见任务优先使用 1 至 3 步，只有确有 4 至 6 条独立检索路径时才增加步骤，但不设固定目标数量。"
        "每一步围绕一个独立取证目标，验收条件必须能由项目代码或知识库证据直接判断，初始步骤全部可并行执行。"
        "如果后续研究取决于术语含义，必须创建‘确认含义后继续取证’的单一步骤；"
        "步骤标题和验收条件不得引用 step_1 等其他步骤。"
        "验收条件中的‘如’、‘例如’只能表示非强制示例，不得变成用户未要求的必备场景。"
        "每一步的产物必须是可直接交给 Writer 的证据集合，不得是跨步骤综合、总体结论、方案或建议；"
        "这些输出由 Global Reviewer 与 Writer 完成。"
        "输出前逐步自检：每一步是否需要不同检索表达或资料范围；"
        "除明确的多对象比较任务外，若两步可由同一批资料回答则合并。"
        "只输出 JSON："
        '{"steps":[{"key":"step_1","title":"明确任务",'
        '"acceptance_criteria":"可由当前证据工具验证的完成条件"}]}。'
    )


async def _request_plan(
    client: ModelClient,
    prompt: str,
    error: str,
) -> tuple[list[PlanStep], dict]:
    raw, usage = await client.complete_with_usage(
        [
            {"role": "system", "content": "你是研究 Planner，只输出指定 JSON。"},
            {"role": "user", "content": prompt},
        ],
        max_tokens=1200,
        thinking_enabled=False,
        thinking_effort="off",
        response_format={"type": "json_object"},
    )
    plan = parse_json_model(raw, ResearchPlan, error, usage)
    return _independent_steps(plan), usage


async def _generate_plan(
    client: ModelClient,
    objective: str,
    max_steps: int,
    required_steps: int,
) -> tuple[list[PlanStep], list[dict]]:
    prompt = _prompt(objective, max_steps, required_steps)
    steps, usage = await _request_plan(client, prompt, "Planner 未返回有效研究计划")
    usages = [usage]
    if len(steps) >= required_steps:
        return steps, usages
    retry_prompt = (
        prompt
        + f"\n上一版只保留了 {len(steps)} 个可独立执行步骤，"
        f"不符合本任务至少 {required_steps} 条独立取证路径的要求，请重新规划。"
    )
    steps, usage = await _request_plan(client, retry_prompt, "Planner 重新规划仍无效")
    usages.append(usage)
    if len(steps) < required_steps:
        raise RuntimeError(
            f"Planner 重新规划后仍只有 {len(steps)} 个独立步骤，"
            f"少于复杂比较任务要求的 {required_steps} 个"
        )
    return steps, usages


async def create_plan(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run:
            return
        profile = session.get(ModelProfile, run.model_profile_id)
        message = session.get(Message, run.user_message_id)
        if not profile or not message:
            raise RuntimeError("研究计划缺少模型或目标")
        scope = RunScopeSnapshot.model_validate_json(run.scope_json)
        objective = message.content
        max_steps = max(1, min(6, run.max_tool_calls // 4))
        required_steps = min(max_steps, _required_comparison_steps(objective, scope))
        fixed_prompt = _prompt(research_context("", scope, 1), max_steps)
        fixed_tokens = serialized_tokens(
            [
                {"role": "system", "content": "你是研究 Planner，只输出指定 JSON。"},
                {"role": "user", "content": fixed_prompt},
            ]
        )
        limits = context_limits(profile, "deep", "off", fixed_tokens)
        objective = research_context(
            objective,
            scope,
            min(get_settings().research_branch_history_max_tokens, limits.history_tokens),
        )
        run.current_activity = "Planner 正在拆分研究任务"
        session.commit()

    client = ModelClient(profile)
    steps, usages = await _generate_plan(
        client,
        objective,
        max_steps,
        required_steps,
    )
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status == "canceling":
            return
        for position, item in enumerate(steps, 1):
            session.add(
                ResearchStep(
                    run_id=run.id,
                    step_key=f"step_{position}",
                    position=position,
                    title=item.title.strip(),
                    depends_on_json="[]",
                    acceptance_criteria=item.acceptance_criteria.strip(),
                    status="pending",
                    current_activity="等待并行研究",
                )
            )
        for item in usages:
            add_model_usage(run, item)
        run.stage = "researching"
        run.status = "queued"
        run.current_activity = "研究计划已生成"
        add_event(
            session,
            run.id,
            "plan",
            "研究计划已生成",
            fields=[{"label": "研究步骤", "value": [item.title for item in steps]}],
        )
        session.commit()
