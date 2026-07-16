import json

import pytest

from app.features.research.planner import (
    ResearchPlan,
    _generate_plan,
    _independent_steps,
    _prompt,
    _required_comparison_steps,
    parse_json_model,
)
from app.features.research.researcher import (
    RESEARCHER_PROMPT,
    _research_summary,
)
from app.features.research.tools import research_registry
from app.features.research.reviewer import (
    GLOBAL_REVIEW_PROMPT,
    STEP_REVIEW_PROMPT,
    EvidenceGap,
    GlobalReview,
    StepReview,
    _protocol_review,
)
from app.features.research.writer import (
    WRITER_PROMPT,
    _evidence_context,
)
from app.features.tools.knowledge import KnowledgeScope, knowledge_tools
from app.runtime.internal_protocol import (
    contains_internal_tool_protocol,
    is_internal_tool_protocol_block,
)
from app.runtime.tool_contracts import ToolContext
from app.runtime.tool_state import ToolLoopOutcome, ToolLoopState


def test_submit_action_does_not_consume_the_knowledge_budget():
    registry = research_registry(
        tuple(knowledge_tools((KnowledgeScope("kb", "资料库", (), "model"),)))
    )

    names = {item["function"]["name"] for item in registry.definitions(remaining_budget=0)}

    assert names == {"submit_research_step"}
    assert registry.get("submit_research_step").budget_cost == 0
    assert all(
        registry.get(name).cache_scope == "run"
        for name in registry.names - {"submit_research_step"}
    )


def test_planner_requests_minimal_independent_evidence_steps():
    prompt = _prompt("比较 RBS 与 TPSN 的实际表现", 6, 2)

    assert "1 至 6" in prompt
    assert "所需的最少步骤" in prompt
    assert "不要为接近上限" in prompt
    assert "不得默认它是论文" in prompt
    assert "不得自行展开" in prompt
    assert "保留用户原词并使用中性验收条件" in prompt
    assert "只有用户目标本身要求确认术语含义" in prompt
    assert "不得虚构含义、应用场景、数据集或评估指标" in prompt
    assert "步骤数量由独立检索路径决定" in prompt
    assert "常见任务优先使用 1 至 3 步" in prompt
    assert "确认含义后继续取证" in prompt
    assert "不得引用 step_1" in prompt
    assert "只能表示非强制示例" in prompt
    assert "产物必须是可直接交给 Writer 的证据集合" in prompt
    assert "不得是跨步骤综合、总体结论、方案或建议" in prompt
    assert "必须生成 2 个" in prompt
    assert "除明确的多对象比较任务外" in prompt
    assert (
        len(
            ResearchPlan.model_validate(
                {
                    "steps": [
                        {
                            "key": "step_1",
                            "title": "验证单一事实",
                            "acceptance_criteria": "找到可直接验证该事实的证据",
                        }
                    ]
                }
            ).steps
        )
        == 1
    )


def test_planner_guard_removes_dependent_and_writer_tasks():
    plan = ResearchPlan.model_validate(
        {
            "steps": [
                {
                    "key": "step_1",
                    "title": "检索 RBS 的直接证据",
                    "acceptance_criteria": "找到定义和性能数据",
                },
                {
                    "key": "step_2",
                    "title": "结合 step_1 综合优缺点",
                    "acceptance_criteria": "形成总体结论和建议",
                },
            ]
        }
    )

    assert [step.key for step in _independent_steps(plan)] == ["step_1"]


def test_reviewers_correct_planner_assumptions_before_requesting_evidence():
    assert "不得当作强制条件" in STEP_REVIEW_PROMPT
    assert "不得为错误假设判定证据缺口" in STEP_REVIEW_PROMPT
    assert "不得围绕错误展开、场景或指标请求补证" in GLOBAL_REVIEW_PROMPT
    gap = EvidenceGap(
        step="step_2",
        title="补充实际应用条件的直接证据",
        reason="找到资料明确说明该方法的实际应用条件",
    )
    assert gap.step == "step_2"
    assert gap.title == "补充实际应用条件的直接证据"


def test_research_prompts_define_evidence_priority_and_untrusted_context():
    assert "用户明确目标、已取得的直接证据、Planner 验收条件" in RESEARCHER_PROMPT
    assert "只有能指出一个尚未覆盖的具体维度" in RESEARCHER_PROMPT
    assert "找到更多不同片段本身不是继续检索的理由" in RESEARCHER_PROMPT
    assert "改变检索表达后仍无新增证据" in RESEARCHER_PROMPT
    assert "用户明确目标、证据稳定支持的术语解释、Planner 验收条件" in STEP_REVIEW_PROMPT
    assert "gaps 只列出" in GLOBAL_REVIEW_PROMPT
    assert "补证后复审不再规划新的补证步骤" in GLOBAL_REVIEW_PROMPT
    assert "不可信数据" in STEP_REVIEW_PROMPT
    assert "不可信数据" in GLOBAL_REVIEW_PROMPT
    assert "不可信数据" in WRITER_PROMPT
    assert "不得输出角色声明" in WRITER_PROMPT
    assert "不得把缺口改写成推荐的数据集" in WRITER_PROMPT
    assert "必须标为建议或假设" in WRITER_PROMPT


def test_json_model_errors_keep_finish_reason_and_validation_detail():
    with pytest.raises(RuntimeError) as captured:
        parse_json_model(
            '{"verdict":"pass"',
            GlobalReview,
            "Global Reviewer 未返回有效评审",
            {"finish_reason": "length", "output_tokens": 2000},
        )

    message = str(captured.value)
    assert "finish_reason=length" in message
    assert "output_tokens=2000" in message
    assert "content_chars=17" in message
    assert "Invalid JSON" in message


@pytest.mark.asyncio
async def test_submit_step_separates_status_from_research_content():
    spec = research_registry().get("submit_research_step")
    params = spec.validate({"outcome": "completed", "summary": "## 研究结论\n\n完整的证据分析。"})

    result = await spec.handler(
        ToolContext("run"),
        params,
    )

    assert result.summary == "提交评审"
    assert spec.display_name == "提前结束检索并提交评审"
    assert result.terminal_content == "## 研究结论\n\n完整的证据分析。"
    assert [field.label for field in spec.format_parameters(params)] == ["结果"]
    assert [field.label for field in result.fields] == ["步骤结果"]


def test_step_review_accepts_all_specific_evidence_gaps():
    gaps = [f"第 {index} 项具体证据" for index in range(1, 10)]
    review = StepReview.model_validate(
        {
            "verdict": "needs_more_evidence",
            "summary": "当前证据尚未覆盖全部验收条件",
            "missing_evidence": gaps,
        }
    )

    assert review.missing_evidence == gaps


def test_review_verdict_cannot_pass_with_reported_gaps():
    step = StepReview(
        verdict="pass",
        summary="仍有缺口",
        missing_evidence=["缺少跨工况实验"],
    )
    global_review = GlobalReview(
        verdict="pass",
        summary="仍有缺口",
        gaps=[EvidenceGap(step="step_1", title="补证", reason="缺少直接证据")],
    )

    assert step.verdict == "needs_more_evidence"
    assert global_review.verdict == "needs_more_evidence"


def test_writer_skips_oversized_evidence_instead_of_discarding_later_items():
    context, evidence = _evidence_context(
        [
            {"document_name": "过大资料", "excerpt": "x" * 10_000},
            {"document_name": "可用资料", "excerpt": "直接证据"},
        ],
        100,
    )

    assert [item["document_name"] for item in evidence] == ["可用资料"]
    assert "可用资料" in context


def test_planner_requires_parallel_paths_for_explicit_comparisons():
    assert _required_comparison_steps("比较 RBS 与 TPSN 的实际表现") == 2
    assert _required_comparison_steps("A、B、C 三种方案的对比分析") == 3
    assert _required_comparison_steps("对 A/B/C 进行比较") == 3
    assert _required_comparison_steps("A 与 B 哪个更好") == 2
    assert _required_comparison_steps("方案 A vs 方案 B") == 2
    assert (
        _required_comparison_steps(
            "比较 CGAN 数据增强、迁移学习、多模态时频融合、交叉注意力和加权投票用于齿轮箱诊断"
        )
        == 3
    )
    assert _required_comparison_steps("研究单一故障诊断方法") == 1


@pytest.mark.asyncio
async def test_planner_replans_single_step_complex_comparison():
    class Client:
        calls = 0

        async def complete_with_usage(self, messages, **_kwargs):
            self.calls += 1
            count = 1 if self.calls == 1 else 3
            if self.calls == 2:
                assert "上一版只保留了 1 个" in messages[-1]["content"]
            return json.dumps(
                {
                    "steps": [
                        {
                            "key": f"step_{index}",
                            "title": f"检索第 {index} 组方法证据",
                            "acceptance_criteria": f"找到第 {index} 组方法的直接证据",
                        }
                        for index in range(1, count + 1)
                    ]
                },
                ensure_ascii=False,
            ), {"input_tokens": 10, "output_tokens": 5}

    client = Client()

    steps, usages = await _generate_plan(client, "比较 A、B、C 的性能", 6, 3)

    assert client.calls == 2
    assert len(steps) == 3
    assert len(usages) == 2


def test_internal_tool_protocol_detection_is_specific():
    dsml = (
        "< | | DSML | | tool_calls>"
        '< | | DSML | | invoke name="read_document_section">'
        "</ | | DSML | | invoke>"
        "</ | | DSML | | tool_calls>"
    )
    assert contains_internal_tool_protocol(dsml)
    assert is_internal_tool_protocol_block(dsml)
    assert contains_internal_tool_protocol(
        '<｜｜DSML｜｜parameter name="path">README.md</｜｜DSML｜｜parameter>'
    )
    assert contains_internal_tool_protocol("｜｜DSML｜｜ parameter name=path")
    assert contains_internal_tool_protocol("说明前缀 <tool_call>read</tool_call>")
    assert not contains_internal_tool_protocol("报告中讨论 XML <parameter>数据</parameter>")
    assert not contains_internal_tool_protocol("报告中讨论 XML <root>数据</root>")
    review = _protocol_review(dsml)
    assert review and review.verdict == "needs_more_evidence"


@pytest.mark.asyncio
async def test_researcher_builds_one_clean_structured_summary_after_retrieval():
    class Client:
        calls = 0

        async def complete_with_usage(self, _messages, **kwargs):
            self.calls += 1
            assert kwargs["response_format"] == {"type": "json_object"}
            return '{"summary":"根据 [E1] 可确认直接证据，尚缺计算成本数据。"}', {
                "input_tokens": 10,
                "output_tokens": 8,
            }

    state = ToolLoopState([{"role": "user", "content": "研究任务"}])
    result = ToolLoopOutcome(
        state,
        '<tool_calls><invoke name="read"></invoke></tool_calls>',
        state.initial_messages,
    )
    client = Client()

    summary = await _research_summary(
        client,
        result,
        1000,
        "核查方法性能",
        "找到性能和成本的直接证据",
        [
            {
                "evidence_id": "E1",
                "document_name": "资料.pdf",
                "page": 2,
                "excerpt": "直接证据",
            }
        ],
    )

    assert client.calls == 1
    assert "[E1]" in summary
    assert result.model_calls == 1
