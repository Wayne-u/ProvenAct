import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.features.chat.memory import MemoryMaintenanceResult
from app.features.chat.models import ConversationRun, ResearchStep, RunEvent, ToolExecution
from app.features.chat.router import run_read
from app.features.chat.scope import KnowledgeScopeSnapshot, RunScopeSnapshot
from app.features.projects.models import Project, ProjectKnowledgeBase
from app.features.research.scheduler import cancel_research_action, process_research_run
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, KnowledgeBase, Message, ModelProfile
from app.runtime.tool_state import ToolLoopOutcome
from app.runtime.workspace.paths import Workspace


@pytest.mark.asyncio
async def test_deep_research_runs_parallel_steps_and_writes_used_citations(
    monkeypatch, tmp_path: Path
):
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
        workspace = Workspace.open(str(tmp_path))
        project = Project(
            name="研究项目",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, kb, project])
        session.flush()
        session.add(ProjectKnowledgeBase(project_id=project.id, knowledge_base_id=kb.id))
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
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
            scope_json=RunScopeSnapshot(
                knowledge_bases=[
                    KnowledgeScopeSnapshot(
                        knowledge_base_id=kb.id,
                        knowledge_base_name=kb.name,
                    )
                ]
            ).model_dump_json(),
            workspace_root=str(workspace.root),
            max_parallel_agents=2,
            max_tool_calls=16,
        )
        session.add(run)
        session.commit()
        ids = run.id, assistant.id, conversation.id, kb.id, profile.id, project.id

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

    async def canceled_researcher(_step_id: str, _allowance: int):
        raise asyncio.CancelledError

    monkeypatch.setattr(
        "app.features.research.scheduler.research_step",
        canceled_researcher,
    )
    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        assistant = session.get(Message, ids[1])
        steps = list(
            session.scalars(
                select(ResearchStep)
                .where(ResearchStep.run_id == run.id)
                .order_by(ResearchStep.position)
            )
        )
        run.status = "queued"
        run.stage = "researching"
        run.tool_calls_used = 0
        assistant.status = "queued"
        steps[0].status = "pending"
        for step in steps[1:]:
            step.status = "completed"
        session.commit()

    with pytest.raises(asyncio.CancelledError):
        await process_research_run(ids[0])
    with SessionLocal() as session:
        assert session.get(ConversationRun, ids[0]).status == "running"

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
        session.execute(
            delete(ProjectKnowledgeBase).where(ProjectKnowledgeBase.project_id == ids[5])
        )
        session.execute(delete(KnowledgeBase).where(KnowledgeBase.id == ids[3]))
        session.execute(delete(ModelProfile).where(ModelProfile.id == ids[4]))
        session.execute(delete(Project).where(Project.id == ids[5]))
        session.commit()
