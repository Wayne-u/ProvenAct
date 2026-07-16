import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.features.chat.memory import MemoryMaintenanceResult
from app.features.chat.models import ConversationRun, ResearchStep, RunEvent, ToolExecution
from app.features.chat.router import _tool_read, run_read
from app.features.research.planner import (
    ResearchPlan,
    _generate_plan,
    _independent_steps,
    _prompt,
    _required_comparison_steps,
    parse_json_model,
)
from app.features.research.protocol import (
    contains_internal_tool_protocol,
    is_internal_tool_protocol_block,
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
from app.features.research.writer import WRITER_PROMPT, _evidence_context
from app.features.research.scheduler import cancel_research_action, process_research_run
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, KnowledgeBase, Message, ModelProfile
from app.features.tools.knowledge import KnowledgeScope, knowledge_tools
from app.runtime.tool_contracts import ToolContext
from app.runtime.tool_state import ToolLoopOutcome, ToolLoopState


def test_submit_action_does_not_consume_the_knowledge_budget():
    registry = research_registry(
        tuple(knowledge_tools(KnowledgeScope("kb", (), "model")))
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


@pytest.mark.asyncio
async def test_deep_research_runs_parallel_steps_and_writes_used_citations(monkeypatch):
    init_database()
    active = 0
    maximum_active = 0
    research_calls = 0
    global_reviews = 0
    writer_prompts: list[str] = []
    writer_kwargs: list[dict] = []
    global_review_kwargs: list[dict] = []
    researcher_thinking: list[str] = []
    researcher_round_limits: list[int] = []
    researcher_choices: list[tuple[str, str]] = []
    researcher_tool_limits: list[int] = []

    class FakeClient:
        def __init__(self, _profile):
            pass

        async def complete_with_usage(self, messages, **_kwargs):
            system = messages[0]["content"]
            usage = {"input_tokens": 20, "output_tokens": 10, "reasoning_tokens": 0}
            if system.startswith("你是研究 Planner"):
                return (
                    json.dumps(
                        {
                            "steps": [
                                {
                                    "key": "step_1",
                                    "title": "验证第一项事实",
                                    "acceptance_criteria": "找到第一项事实的直接证据",
                                },
                                {
                                    "key": "step_2",
                                    "title": "验证第二项事实",
                                    "acceptance_criteria": "找到第二项事实的直接证据",
                                },
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    usage,
                )
            if "Evidence Reviewer" in system:
                return (
                    json.dumps(
                        {
                            "verdict": "pass",
                            "summary": "证据直接覆盖验收条件",
                            "missing_evidence": [],
                        },
                        ensure_ascii=False,
                    ),
                    usage,
                )
            if system.startswith("你是 Researcher 摘要编辑器"):
                return (
                    json.dumps(
                        {"summary": "工具轮次结束后的步骤摘要"},
                        ensure_ascii=False,
                    ),
                    usage,
                )
            if system.startswith("你是研究团队的 Global Reviewer"):
                nonlocal global_reviews
                global_reviews += 1
                global_review_kwargs.append(_kwargs)
                if global_reviews == 1:
                    return (
                        json.dumps(
                            {
                                "verdict": "needs_more_evidence",
                                "summary": "第二项事实还需要一条直接证据",
                                "gaps": [
                                    {
                                        "step": "step_2",
                                        "title": "补充第二项事实的直接证据",
                                        "reason": "找到一条可直接验证第二项事实的资料",
                                    }
                                ],
                                "report_constraints": [],
                            },
                            ensure_ascii=False,
                        ),
                        usage,
                    )
                return (
                    json.dumps(
                        {
                            "verdict": "needs_more_evidence",
                            "summary": "剩余问题只能在报告中披露",
                            "gaps": [
                                {
                                    "step": "step_2",
                                    "title": "补充仍缺失的资料",
                                    "reason": "当前资料未直接覆盖剩余条件",
                                }
                            ],
                            "report_constraints": ["报告需说明资料范围限制"],
                        },
                        ensure_ascii=False,
                    ),
                    usage,
                )
            writer_prompts.append(messages[-1]["content"])
            writer_kwargs.append(_kwargs)
            report = (
                "# 综合报告\n\n第一项事实获得了直接证据支持 [1]。"
                + "研究结果围绕目标进行了系统整理，并区分了直接证据与综合判断。" * 12
                + "\n\n## 研究空白\n\n现有资料没有显示额外的关键缺口。"
            )
            return report, usage

    async def fake_outcome_merge(*_args, **_kwargs):
        return MemoryMaintenanceResult("not_needed", {}, None)

    async def fake_tool_loop(_client, state, _runtime, context, **_kwargs):
        nonlocal active, maximum_active, research_calls
        active += 1
        maximum_active = max(maximum_active, active)
        await asyncio.sleep(0.02)
        active -= 1
        research_calls += 1
        researcher_thinking.append(_kwargs["thinking_effort"])
        researcher_round_limits.append(_kwargs["max_calls_per_round"])
        researcher_choices.append((_kwargs["tool_choice"], _kwargs["tool_policy"]))
        researcher_tool_limits.append(_kwargs["max_tool_calls"])
        terminated_by_tool = "submit_research_step" if research_calls % 2 else ""
        suffix = context.step_id[-4:]
        citation = {
            "document_id": f"doc-{suffix}",
            "document_name": f"资料-{suffix}.pdf",
            "chunk_id": f"chunk-{suffix}",
            "page": 2,
            "excerpt": "直接证据内容",
        }
        state.citations = [citation]
        state.input_tokens = 15
        state.output_tokens = 5
        state.tool_calls_used = 1
        return ToolLoopOutcome(
            state,
            "步骤研究完成" if terminated_by_tool else "",
            [],
            terminated_by_tool=terminated_by_tool,
            stop_reason="terminal_tool" if terminated_by_tool else "budget_exhausted",
        )

    for module in (
        "app.features.research.planner.ModelClient",
        "app.features.research.researcher.ModelClient",
        "app.features.research.reviewer.ModelClient",
        "app.features.research.writer.ModelClient",
    ):
        monkeypatch.setattr(module, FakeClient)
    monkeypatch.setattr("app.features.research.researcher.run_tool_loop", fake_tool_loop)
    monkeypatch.setattr(
        "app.features.research.writer.merge_research_outcome",
        fake_outcome_merge,
    )

    with SessionLocal() as session:
        embedding = session.scalar(select(ModelProfile).where(ModelProfile.kind == "embedding"))
        profile = ModelProfile(
            name="远程研究测试",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="research-test",
            context_window=200_000,
            max_output_tokens=16_000,
        )
        kb = KnowledgeBase(name=f"深度研究-{uuid4()}", embedding_profile_id=embedding.id)
        session.add_all([profile, kb])
        session.flush()
        conversation = Conversation(knowledge_base_id=kb.id, chat_profile_id=profile.id)
        session.add(conversation)
        session.flush()
        user = Message(conversation_id=conversation.id, role="user", content="研究两个事实")
        assistant = Message(
            conversation_id=conversation.id, role="assistant", content="", status="queued"
        )
        session.add_all([user, assistant])
        session.flush()
        run = ConversationRun(
            conversation_id=conversation.id,
            user_message_id=user.id,
            assistant_message_id=assistant.id,
            mode="deep_research",
            model_profile_id=profile.id,
            thinking_effort="medium",
            max_parallel_agents=2,
            max_tool_calls=16,
        )
        session.add(run)
        session.commit()
        ids = run.id, assistant.id, conversation.id, kb.id, profile.id

    for _cycle in range(8):
        await process_research_run(ids[0])

    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        assistant = session.get(Message, ids[1])
        assert maximum_active == 2
        assert run.status == "succeeded"
        assert run.stage == "done"
        steps = session.scalars(select(ResearchStep).where(ResearchStep.run_id == run.id)).all()
        assert len(steps) == 3
        assert {step.current_activity for step in steps} == {"已通过评审"}
        supplement = next(step for step in steps if step.supplemental)
        assert supplement.title == "补充第二项事实的直接证据"
        assert json.loads(supplement.depends_on_json) == ["step_2"]
        assert supplement.acceptance_criteria == "找到一条可直接验证第二项事实的资料"
        global_event_titles = list(
            session.scalars(
                select(RunEvent.title).where(
                    RunEvent.run_id == run.id,
                    RunEvent.step_id.is_(None),
                    RunEvent.event_type == "review",
                )
            )
        )
        assert global_event_titles == [
            "Global Reviewer 已完成首次总评",
            "Global Reviewer 已完成补证后复审",
        ]
        assert all(item == "off" for item in researcher_thinking)
        assert all(item == 1 for item in researcher_round_limits)
        assert all(item == ("auto", "required") for item in researcher_choices)
        assert researcher_tool_limits[:2] == [7, 7]
        assert researcher_tool_limits[2:] == [4]
        assert all(item["thinking_enabled"] is False for item in global_review_kwargs)
        assert all(item["thinking_effort"] == "off" for item in global_review_kwargs)
        assert writer_kwargs[-1]["thinking_enabled"] is False
        assert writer_kwargs[-1]["thinking_effort"] == "off"
        assert json.loads(run.global_review_json)["report_constraints"] == [
            "报告需说明资料范围限制",
            "当前资料未直接覆盖剩余条件",
        ]
        assert json.loads(run.global_review_json)["gaps"] == []
        summaries = [json.loads(step.result_json)["summary"] for step in steps]
        assert "工具轮次结束后的步骤摘要" in summaries
        assert "工具轮次结束后的步骤摘要" not in writer_prompts[-1]
        assert "证据直接覆盖验收条件" in writer_prompts[-1]
        assert "报告需说明资料范围限制" in writer_prompts[-1]
        read = run_read(session, run)
        assert {step.result_summary for step in read.steps} == set(summaries)
        assert "# 综合报告" in assistant.content
        assert "## 引用清单" not in assistant.content
        citations = json.loads(assistant.citations_json)
        assert len(citations) == 1
        assert citations[0]["index"] == 1

    legacy_summary = "## 历史研究结论\n\n旧数据中的完整摘要。"
    legacy_execution = ToolExecution(
        id="legacy-tool",
        run_id=ids[0],
        step_id=None,
        call_id="legacy-call",
        tool_name="submit_research_step",
        arguments_json=json.dumps(
            [
                {"label": "结果", "value": "完成"},
                {"label": "摘要", "value": legacy_summary},
            ],
            ensure_ascii=False,
        ),
        result_json=json.dumps(
            {
                "display_name": "提交研究步骤",
                "summary": legacy_summary,
                "fields": [
                    {"label": "步骤结果", "value": "提交评审"},
                    {"label": "摘要", "value": legacy_summary},
                ],
            },
            ensure_ascii=False,
        ),
        citations_json="[]",
        status="succeeded",
        elapsed_ms=10,
    )
    legacy_read = _tool_read(legacy_execution)
    assert legacy_read.display_name == "提前结束检索并提交评审"
    assert legacy_read.summary == "提交评审"
    assert [field.label for field in legacy_read.parameters] == ["结果"]
    assert [field.label for field in legacy_read.results] == ["步骤结果"]

    planning_started = asyncio.Event()

    async def wait_during_planning(_run_id: str):
        planning_started.set()
        await asyncio.Future()

    monkeypatch.setattr("app.features.research.scheduler.create_plan", wait_during_planning)
    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        assistant = session.get(Message, ids[1])
        run.status = "queued"
        run.stage = "planning"
        assistant.status = "queued"
        session.commit()
    processing = asyncio.create_task(process_research_run(ids[0]))
    await planning_started.wait()
    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        run.status = "canceling"
        session.commit()
    assert cancel_research_action(ids[0])
    await processing

    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        assistant = session.get(Message, ids[1])
        assert run.status == "canceled"
        assert run.stage == "canceled"
        assert assistant.status == "canceled"
        session.execute(delete(RunEvent).where(RunEvent.run_id == run.id))
        session.execute(delete(ToolExecution).where(ToolExecution.run_id == run.id))
        session.execute(delete(ResearchStep).where(ResearchStep.run_id == run.id))
        session.delete(run)
        session.execute(delete(Message).where(Message.conversation_id == ids[2]))
        session.execute(delete(Conversation).where(Conversation.id == ids[2]))
        session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == ids[3]))
        session.execute(delete(ModelProfile).where(ModelProfile.id == ids[4]))
        session.commit()
