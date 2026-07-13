import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.database import SessionLocal, init_database
from app.features.agent.models import AgentEvent, AgentResearchSubtask, AgentTask, AgentToolExecution
from app.features.agent.prompts import RESEARCHER_PROMPT, plan_prompt
from app.features.agent.schemas import AgentTaskCreate
from app.features.agent.runner import (
    _compact_research_messages,
    _finalize_report_citations,
    _merge_evidence,
    _parse_global_review,
    _parse_plan,
    _reconcile_research,
    _execute_research_tool,
    _research_once,
    _reserve_actions,
    process_agent_step,
)
from app.features.agent.tools import TOOL_MODELS, ToolInputError, execute_tool, tool_definitions
from app.model_budget import agent_decision_budget
from app.models import Document, DocumentFolder, KnowledgeBase, ModelProfile, User


def test_researcher_tools_are_explicit_read_only_whitelist():
    names = {item["function"]["name"] for item in tool_definitions()}
    assert names == set(TOOL_MODELS)
    assert "complete_research_step" in names
    assert "finish_report" not in names
    assert "run_shell" not in names
    assert "browse_web" not in names
    assert "不可信数据" in RESEARCHER_PROMPT


def test_tool_budget_accepts_only_16_to_64():
    assert AgentTaskCreate(
        knowledge_base_id="kb", objective="验证工具预算可以配置为六十四", max_tool_calls=64
    ).max_tool_calls == 64
    with pytest.raises(ValueError):
        AgentTaskCreate(
            knowledge_base_id="kb", objective="验证工具预算下限不能过低", max_tool_calls=15
        )
    with pytest.raises(ValueError):
        AgentTaskCreate(
            knowledge_base_id="kb", objective="验证工具预算上限不能过高", max_tool_calls=65
        )


def test_planner_receives_current_date_for_relative_acceptance_windows():
    assert "当前日期：2026-07-13" in plan_prompt("检索近五年研究", 16, "2026-07-13")


def test_initial_plan_is_compiled_to_independent_evidence_tasks():
    plan = _parse_plan(
        json.dumps(
            {
                "steps": [
                    {
                        "key": "step_1",
                        "title": "提取协议的同步精度数据",
                        "depends_on": [],
                        "acceptance_criteria": "获得带来源位置的精度证据",
                    },
                    {
                        "key": "step_2",
                        "title": "分析协议的主要误差来源",
                        "depends_on": [],
                        "acceptance_criteria": "获得至少一种明确误差来源",
                    },
                    {
                        "key": "step_3",
                        "title": "比较两类方法的适用条件",
                        "depends_on": ["step_1", "step_2"],
                        "acceptance_criteria": "形成有双方证据的比较",
                    },
                ]
            },
            ensure_ascii=False,
        )
    )
    assert all(item["depends_on"] == [] for item in plan)


def test_research_compaction_keeps_complete_tool_pairs_after_review_feedback():
    def tool_turn(number: int) -> list[dict]:
        call_id = f"call-{number}"
        return [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {"name": "read_document_section", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": call_id, "content": f"证据 {number}"},
            {"role": "user", "content": "继续当前步骤；证据充分后提交步骤结果。"},
        ]

    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "task"},
        {"role": "user", "content": "当前步骤证据：旧摘要"},
        *tool_turn(1),
        *tool_turn(2),
        *tool_turn(3),
        {"role": "user", "content": "Step Reviewer 要求补证：补充量化数据"},
    ]
    compacted = _compact_research_messages(
        messages,
        [{"document_id": "doc-1", "document_name": "资料", "page": 1, "excerpt": "新证据"}],
        agent_decision_budget(200000, True),
    )

    assistant_ids = {
        call["id"]
        for message in compacted
        for call in message.get("tool_calls", [])
    }
    tool_ids = {
        message["tool_call_id"] for message in compacted if message["role"] == "tool"
    }
    assert assistant_ids == tool_ids == {"call-2", "call-3"}
    assert "document_id=doc-1" in compacted[2]["content"]
    assert compacted[-1]["content"] == "Step Reviewer 要求补证：补充量化数据"


def test_report_keeps_only_used_sources_and_renumbers_markers():
    evidence = [
        {"document_id": "doc-a", "document_name": "文档 A", "page": 1, "section": "甲"},
        {"document_id": "doc-a", "document_name": "文档 A", "page": 1, "section": "甲"},
        {"document_id": "doc-b", "document_name": "文档 B", "page": 2, "section": "乙"},
        {"document_id": "doc-c", "document_name": "未使用文档", "page": 3},
    ]

    report, citations = _finalize_report_citations(
        "结论一[2, 3]，再次引用[2，3]，部分无效[2, 9]。\n\n## 引用清单\n\n旧清单",
        evidence,
    )

    assert "结论一[1, 2]" in report
    assert "再次引用[1, 2]" in report
    assert "部分无效[1]" in report
    assert "[9]" not in report
    assert [item["document_id"] for item in citations] == ["doc-a", "doc-b"]
    assert report.count("## 引用清单") == 1


def test_global_review_is_strict_and_limits_gaps():
    review = _parse_global_review(
        json.dumps(
            {
                "verdict": "needs_more_evidence",
                "summary": "仍有缺口",
                "gaps": [
                    {"step": f"补充研究步骤 {index}", "reason": f"缺少关键证据来源 {index}"}
                    for index in range(5)
                ],
                "report_constraints": ["不得扩展结论"],
            },
            ensure_ascii=False,
        )
    )
    assert len(review["gaps"]) == 3
    with pytest.raises(RuntimeError, match="verdict"):
        _parse_global_review('{"verdict":"maybe"}')


def test_evidence_merges_step_coverage_without_duplication():
    first = {
        "document_id": "doc-1",
        "page": 2,
        "section": "结果",
        "excerpt": "精度为 1 微秒",
        "step_keys": ["step_1"],
    }
    second = {**first, "step_keys": ["step_3"]}
    merged = _merge_evidence([first, second])
    assert len(merged) == 1
    assert merged[0]["step_keys"] == ["step_1", "step_3"]


def test_scheduler_dispatches_independent_steps_up_to_parallel_limit():
    init_database()
    with SessionLocal() as session:
        user = session.scalar(select(User))
        chat = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
        kb = KnowledgeBase(name="并行调度测试库", embedding_profile_id=session.scalar(
            select(ModelProfile.id).where(ModelProfile.kind == "embedding")
        ))
        session.add(kb)
        session.flush()
        task = AgentTask(
            user_id=user.id,
            knowledge_base_id=kb.id,
            model_profile_id=chat.id,
            title="并行调度",
            objective="验证独立步骤能够并行调度",
            stage="researching",
            status="running",
            max_parallel_agents=3,
        )
        session.add(task)
        session.flush()
        session.add_all(
            [
                AgentResearchSubtask(
                    task_id=task.id,
                    step_key="step_1",
                    position=1,
                    title="研究第一个独立问题",
                    acceptance_criteria="获得第一类证据",
                ),
                AgentResearchSubtask(
                    task_id=task.id,
                    step_key="step_2",
                    position=2,
                    title="研究第二个独立问题",
                    acceptance_criteria="获得第二类证据",
                ),
                AgentResearchSubtask(
                    task_id=task.id,
                    step_key="step_3",
                    position=3,
                    title="综合前两个研究问题",
                    depends_on_json='["step_1","step_2"]',
                    acceptance_criteria="形成综合比较证据",
                ),
            ]
        )
        session.commit()
        task_id = task.id
    actions = _reserve_actions(task_id)
    assert len(actions) == 3
    assert {item[0] for item in actions} == {"research"}
    with SessionLocal() as session:
        third = session.scalar(
            select(AgentResearchSubtask).where(
                AgentResearchSubtask.task_id == task_id,
                AgentResearchSubtask.step_key == "step_3",
            )
        )
        assert third.status == "researching"


def test_budget_exhaustion_reviews_existing_evidence_instead_of_discarding_it():
    init_database()
    with SessionLocal() as session:
        user = session.scalar(select(User))
        chat = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
        embedding_id = session.scalar(select(ModelProfile.id).where(ModelProfile.kind == "embedding"))
        kb = KnowledgeBase(name="预算评审测试库", embedding_profile_id=embedding_id)
        session.add(kb)
        session.flush()
        task = AgentTask(
            user_id=user.id,
            knowledge_base_id=kb.id,
            model_profile_id=chat.id,
            title="预算评审",
            objective="验证预算耗尽后已有证据仍然进入评审",
            status="running",
            stage="researching",
            max_tool_calls=16,
            tool_calls_used=16,
        )
        session.add(task)
        session.flush()
        subtask = AgentResearchSubtask(
            task_id=task.id,
            step_key="step_1",
            position=1,
            title="检查已有研究证据",
            acceptance_criteria="已有证据必须交给 Reviewer 判断",
            status="ready",
            evidence_json=json.dumps(
                [
                    {
                        "document_id": "doc-1",
                        "document_name": "测试资料",
                        "page": 1,
                        "section": "结果",
                        "excerpt": "已有能够评审的证据",
                        "step_keys": ["step_1"],
                    }
                ],
                ensure_ascii=False,
            ),
        )
        session.add(subtask)
        session.commit()
        task_id = task.id
        subtask_id = subtask.id

    _reconcile_research(task_id, [], [])
    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        subtask = session.get(AgentResearchSubtask, subtask_id)
        assert task.status == "queued"
        assert subtask.status == "reviewing"
        assert "提交现有 1 条证据评审" in json.loads(subtask.result_json)["summary"]
    actions = _reserve_actions(task_id)
    assert actions == [("review", subtask_id, None)]


@pytest.mark.asyncio
async def test_parallel_researchers_commit_without_sqlite_locking(monkeypatch):
    init_database()
    with SessionLocal() as session:
        user = session.scalar(select(User))
        chat = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
        embedding_id = session.scalar(select(ModelProfile.id).where(ModelProfile.kind == "embedding"))
        kb = KnowledgeBase(name="并行写入测试库", embedding_profile_id=embedding_id)
        session.add(kb)
        session.flush()
        task = AgentTask(
            user_id=user.id,
            knowledge_base_id=kb.id,
            model_profile_id=chat.id,
            title="并行写入",
            objective="验证两个研究分支能够同时完成并可靠写入数据库",
            stage="researching",
            status="running",
            max_parallel_agents=2,
        )
        session.add(task)
        session.flush()
        subtasks = [
            AgentResearchSubtask(
                task_id=task.id,
                step_key=f"step_{index}",
                position=index,
                title=f"独立研究分支 {index}",
                acceptance_criteria="确认当前测试场景没有可用知识库证据",
                status="researching",
            )
            for index in (1, 2)
        ]
        session.add_all(subtasks)
        session.commit()
        subtask_ids = [item.id for item in subtasks]

    active = 0
    peak = 0

    async def decide(*_args, **_kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.03)
        active -= 1
        return (
            {
                "tool_calls": [
                    {
                        "id": f"call-{peak}-{active}",
                        "type": "function",
                        "function": {
                            "name": "complete_research_step",
                            "arguments": json.dumps(
                                {
                                    "outcome": "insufficient",
                                    "summary": "测试知识库未提供材料，因此当前分支无法形成可靠证据结论",
                                },
                                ensure_ascii=False,
                            ),
                        },
                    }
                ]
            },
            {"input_tokens": 10, "output_tokens": 5},
        )

    monkeypatch.setattr(
        "app.features.agent.runner.ModelClient.tool_decision_with_usage",
        decide,
    )
    results = await asyncio.gather(
        _research_once(subtask_ids[0], 1),
        _research_once(subtask_ids[1], 2),
    )
    assert peak == 2
    assert {item["event_type"] for item in results} == {"tool_result"}
    with SessionLocal() as session:
        rows = list(
            session.scalars(
                select(AgentResearchSubtask).where(AgentResearchSubtask.id.in_(subtask_ids))
            )
        )
        assert {item.status for item in rows} == {"reviewing"}
        assert len(
            list(
                session.scalars(
                    select(AgentToolExecution).where(
                        AgentToolExecution.subtask_id.in_(subtask_ids)
                    )
                )
            )
        ) == 2


@pytest.mark.asyncio
async def test_local_retrieval_is_serialized_inside_parallel_research(monkeypatch):
    active = 0
    peak = 0

    async def execute(*_args, **_kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.03)
        active -= 1
        return {}, []

    monkeypatch.setattr("app.features.agent.runner.execute_tool", execute)
    await asyncio.gather(
        _execute_research_tool(None, None, "search_knowledge_base", {"query": "CGAN"}),
        _execute_research_tool(None, None, "search_knowledge_base", {"query": "多模态"}),
    )
    assert peak == 1


@pytest.mark.asyncio
async def test_full_parallel_research_review_and_writer_flow(monkeypatch):
    init_database()
    with SessionLocal() as session:
        user = session.scalar(select(User))
        embedding_id = session.scalar(select(ModelProfile.id).where(ModelProfile.kind == "embedding"))
        profile = ModelProfile(
            name="Agent 编排模拟远程模型",
            kind="chat",
            provider="deepseek",
            base_url="https://api.deepseek.com",
            model="deepseek-chat",
            context_window=200000,
        )
        kb = KnowledgeBase(name="Agent 全流程测试库", embedding_profile_id=embedding_id)
        session.add_all([profile, kb])
        session.flush()
        task = AgentTask(
            user_id=user.id,
            knowledge_base_id=kb.id,
            model_profile_id=profile.id,
            title="全流程编排",
            objective="验证并行研究、交叉评审和最终写作能够完整闭环",
            max_parallel_agents=2,
        )
        session.add(task)
        session.commit()
        task_id = task.id

    async def complete(_client, messages, **_kwargs):
        system = messages[0]["content"]
        if "Planner" in system:
            content = json.dumps(
                {
                    "steps": [
                        {
                            "key": f"step_{index}",
                            "title": title,
                            "depends_on": [],
                            "acceptance_criteria": "提交明确结果并说明证据是否充分",
                        }
                        for index, title in enumerate(
                            ["第一研究分支", "第二研究分支", "第三研究分支"], 1
                        )
                    ]
                },
                ensure_ascii=False,
            )
        elif "Evidence Reviewer" in system:
            content = '{"verdict":"pass","summary":"步骤结论已明确","missing_evidence":[],"research_feedback":""}'
        elif "Global Reviewer" in system:
            content = '{"verdict":"pass","summary":"整体覆盖完整","gaps":[],"report_constraints":[]}'
        else:
            content = "# 综合结论\n\n" + "编排验证报告正文。" * 80
        return content, {"input_tokens": 20, "output_tokens": 10, "finish_reason": "stop"}

    async def decide(_client, messages, *_args, **_kwargs):
        second_branch = "第二研究分支" in messages[1]["content"]
        if second_branch:
            name = "list_documents"
            arguments = {"max_results": 5}
        else:
            name = "complete_research_step"
            arguments = {
                "outcome": "insufficient",
                "summary": "模拟知识库没有材料，因此当前分支明确提交证据不足结论",
            }
        return (
            {
                "tool_calls": [
                    {
                        "id": f"call-{name}-{len(messages)}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(arguments)},
                    }
                ]
            },
            {"input_tokens": 10, "output_tokens": 5},
        )

    monkeypatch.setattr("app.features.agent.runner.ModelClient.complete_with_usage", complete)
    monkeypatch.setattr(
        "app.features.agent.runner.ModelClient.tool_decision_with_usage",
        decide,
    )
    for _ in range(12):
        await process_agent_step(task_id)
        with SessionLocal() as session:
            if session.get(AgentTask, task_id).status == "succeeded":
                break

    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        assert task.status == "succeeded"
        assert task.tool_calls_used < task.max_tool_calls
        assert len(task.report_markdown) >= 300
        steps = list(
            session.scalars(
                select(AgentResearchSubtask)
                .where(AgentResearchSubtask.task_id == task_id)
                .order_by(AgentResearchSubtask.position)
            )
        )
        assert all(item.status == "completed" for item in steps)
        assert steps[1].tool_calls_used == 3
        assert steps[1].review_round == 1
        dispatches = [
            json.loads(item.payload_json)["actions"]
            for item in session.scalars(
                select(AgentEvent).where(
                    AgentEvent.task_id == task_id,
                    AgentEvent.event_type == "parallel_dispatch",
                )
            )
        ]
        assert any({item["kind"] for item in actions} == {"research", "review"} for actions in dispatches)


@pytest.mark.asyncio
async def test_complete_step_validates_schema():
    result, citations = await execute_tool(
        None,
        None,
        "complete_research_step",
        {"outcome": "insufficient", "summary": "当前知识库缺少能够支撑该结论的材料，因此不能形成可靠结论"},
    )
    assert result["outcome"] == "insufficient"
    assert citations == []
    with pytest.raises(ToolInputError, match="outcome"):
        await execute_tool(
            None,
            None,
            "complete_research_step",
            {"outcome": "unknown", "summary": "当前知识库缺少能够支撑该结论的材料，因此不能形成可靠结论"},
        )


@pytest.mark.asyncio
async def test_agent_search_uses_standard_retrieval_path(monkeypatch):
    received = {}

    async def retrieve(*_args, **kwargs):
        received.update(kwargs)
        return SimpleNamespace(standalone_question="TPSN", selected_evidence=[])

    monkeypatch.setattr("app.features.agent.tools.retrieve", retrieve)
    task = SimpleNamespace(
        knowledge_base_id="kb",
        model_profile_id="chat",
        retrieval_folder_ids_json="[]",
    )

    result, citations = await execute_tool(
        None,
        task,
        "search_knowledge_base",
        {"query": "TPSN"},
    )

    assert received == {"chat_profile_id": "chat", "retrieval_folder_ids": []}
    assert result == {"query": "TPSN", "results": []}
    assert citations == []


@pytest.mark.asyncio
async def test_agent_rejects_documents_outside_folder_scope():
    init_database()
    with SessionLocal() as session:
        embedding = session.scalar(select(ModelProfile).where(ModelProfile.kind == "embedding"))
        chat = session.scalar(select(ModelProfile).where(ModelProfile.kind == "chat"))
        user = session.scalar(select(User))
        kb = KnowledgeBase(name="Agent 文件夹范围测试", embedding_profile_id=embedding.id)
        session.add(kb)
        session.flush()
        allowed = DocumentFolder(knowledge_base_id=kb.id, name="允许")
        blocked = DocumentFolder(knowledge_base_id=kb.id, name="禁止")
        session.add_all([allowed, blocked])
        session.flush()
        document = Document(
            knowledge_base_id=kb.id,
            primary_folder_id=blocked.id,
            name="范围外资料.md",
            source_type="file",
            stored_path="scope-test.md",
            sha256="scope-test-document",
            mime_type="text/markdown",
            status="succeeded",
        )
        session.add(document)
        session.flush()
        task = AgentTask(
            user_id=user.id,
            knowledge_base_id=kb.id,
            model_profile_id=chat.id,
            title="范围测试",
            objective="验证 Agent 文件夹范围",
            retrieval_folder_ids_json=json.dumps([allowed.id]),
        )
        session.add(task)
        session.commit()
        with pytest.raises(ToolInputError, match="@文件夹范围"):
            await execute_tool(
                session,
                task,
                "get_document_metadata",
                {"document_id": document.id},
            )
        with pytest.raises(ToolInputError, match="文档 ID 不存在.*list_documents"):
            await execute_tool(
                session,
                task,
                "get_document_metadata",
                {"document_id": "00000000-0000-0000-0000-000000000000"},
            )


@pytest.mark.asyncio
async def test_tool_argument_errors_remain_recoverable():
    with pytest.raises(ToolInputError, match="max_results.*less than or equal to 12"):
        await execute_tool(
            None, None, "search_knowledge_base", {"query": "时间同步", "max_results": 15}
        )
