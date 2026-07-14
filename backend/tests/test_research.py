import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.features.chat.models import ConversationRun, ResearchStep, RunEvent, ToolExecution
from app.features.research.researcher import research_registry
from app.features.research.reviewer import StepReview
from app.features.research.scheduler import cancel_research_action, process_research_run
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, KnowledgeBase, Message, ModelProfile
from app.runtime.tool_loop import ToolLoopResult


def test_research_budget_exhaustion_only_exposes_submit_action():
    registry = research_registry()

    names = {
        item["function"]["name"]
        for item in registry.definitions(budget_exhausted=True)
    }

    assert names == {"submit_research_step"}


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


@pytest.mark.asyncio
async def test_deep_research_runs_parallel_steps_and_writes_used_citations(monkeypatch):
    init_database()
    active = 0
    maximum_active = 0
    research_calls = 0

    class FakeClient:
        def __init__(self, _profile):
            pass

        async def complete_with_usage(self, messages, **_kwargs):
            system = messages[0]["content"]
            usage = {"input_tokens": 20, "output_tokens": 10, "reasoning_tokens": 0}
            if "Planner" in system:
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
            if "Global Reviewer" in system:
                return (
                    json.dumps(
                        {
                            "verdict": "pass",
                            "summary": "所有研究步骤均已覆盖",
                            "gaps": [],
                            "report_constraints": [],
                        },
                        ensure_ascii=False,
                    ),
                    usage,
                )
            report = (
                "# 综合报告\n\n第一项事实获得了直接证据支持 [1]。"
                + "研究结果围绕目标进行了系统整理，并区分了直接证据与综合判断。" * 12
                + "\n\n## 研究空白\n\n现有资料没有显示额外的关键缺口。"
            )
            return report, usage

    async def fake_tool_loop(_client, _messages, _invoker, context, **_kwargs):
        nonlocal active, maximum_active, research_calls
        active += 1
        maximum_active = max(maximum_active, active)
        await asyncio.sleep(0.02)
        active -= 1
        research_calls += 1
        terminated_by_tool = "submit_research_step" if research_calls % 2 else ""
        suffix = context.step_id[-4:]
        citation = {
            "document_id": f"doc-{suffix}",
            "document_name": f"资料-{suffix}.pdf",
            "chunk_id": f"chunk-{suffix}",
            "page": 2,
            "excerpt": "直接证据内容",
        }
        return ToolLoopResult(
            content=(
                "步骤研究完成"
                if terminated_by_tool
                else "<|DSML|function_calls>不应进入事件摘要"
            ),
            messages=[],
            citations=[citation],
            input_tokens=15,
            output_tokens=5,
            tool_calls_used=1,
            terminated_by_tool=terminated_by_tool,
        )

    for module in (
        "app.features.research.planner.ModelClient",
        "app.features.research.researcher.ModelClient",
        "app.features.research.reviewer.ModelClient",
        "app.features.research.writer.ModelClient",
    ):
        monkeypatch.setattr(module, FakeClient)
    monkeypatch.setattr("app.features.research.researcher.run_tool_loop", fake_tool_loop)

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

    for _cycle in range(5):
        await process_research_run(ids[0])

    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        assistant = session.get(Message, ids[1])
        assert maximum_active == 2
        assert run.status == "succeeded"
        assert run.stage == "done"
        steps = session.scalars(
            select(ResearchStep).where(ResearchStep.run_id == run.id)
        ).all()
        assert len(steps) == 2
        summaries = [json.loads(step.result_json)["summary"] for step in steps]
        assert any("工具或轮次边界" in summary for summary in summaries)
        assert all("DSML" not in summary for summary in summaries)
        assert "# 综合报告" in assistant.content
        assert "## 引用清单" not in assistant.content
        citations = json.loads(assistant.citations_json)
        assert len(citations) == 1
        assert citations[0]["index"] == 1

    planning_started = asyncio.Event()

    async def wait_during_planning(_run_id: str):
        planning_started.set()
        await asyncio.Future()

    monkeypatch.setattr(
        "app.features.research.scheduler.create_plan", wait_during_planning
    )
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
