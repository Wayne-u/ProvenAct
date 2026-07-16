import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.features.chat.models import ConversationRun, ResearchStep, RunEvent
from app.features.chat.scope import (
    KnowledgeFolderScopeSnapshot,
    KnowledgeScopeSnapshot,
    RunScopeSnapshot,
    ScopeError,
)
from app.features.projects.models import Project
from app.features.research.planner import _prompt, _required_comparison_steps
from app.features.research.researcher import research_step
from app.features.research.scheduler import process_research_run
from app.features.research.scope_context import research_context
from app.features.research.writer import (
    _evidence_context,
    _finalize_report,
    _summary,
    finalize_citations,
)
from app.persistence.database import SessionLocal, init_database
from app.persistence.models import Conversation, Message, ModelProfile, utcnow
from app.runtime.tool_state import ToolLoopOutcome
from app.runtime.workspace.paths import Workspace


def test_writer_keeps_knowledge_base_name_and_rejects_absolute_code_paths():
    context, _ = _evidence_context(
        [
            {
                "source_type": "document",
                "knowledge_base_name": "产品资料",
                "document_name": "设计说明.pdf",
                "excerpt": "接口约束",
            }
        ],
        100,
    )
    assert "产品资料/设计说明.pdf" in context

    with pytest.raises(RuntimeError, match="项目相对路径"):
        finalize_citations(
            "实现结论 [1]",
            [
                {
                    "source_type": "code",
                    "path": "C:/private/project/service.py",
                    "locator": "L1-L2",
                    "excerpt": "secret",
                }
            ],
        )


def test_writer_rejects_reference_only_output_without_summary_fallback():
    reference_only = "\n## 引用清单\n" + "仅列出来源，不包含研究正文。" * 8

    with pytest.raises(RuntimeError, match="Writer 未生成有效研究报告"):
        _finalize_report(reference_only, [])

    report = "研究正文提供了足够具体且可验证的结论。" * 4
    assert _summary(report) == report


def test_planner_uses_structured_multi_knowledge_scope_for_comparison():
    scope = RunScopeSnapshot(
        knowledge_explicit=True,
        knowledge_bases=[
            KnowledgeScopeSnapshot(
                knowledge_base_id="kb-method-a",
                knowledge_base_name="方法 A 资料",
                folders=[
                    KnowledgeFolderScopeSnapshot(
                        folder_id="folder-a",
                        display_path="实验/变工况",
                    )
                ],
            ),
            KnowledgeScopeSnapshot(
                knowledge_base_id="kb-method-b",
                knowledge_base_name="方法 B 资料",
            ),
        ],
    )
    objective = "比较两者在小样本条件下的适用性"
    context = research_context(objective, scope, 1_000)
    prompt = _prompt(
        context,
        max_steps=6,
        required_steps=_required_comparison_steps(objective, scope),
    )

    assert _required_comparison_steps(objective, scope) == 2
    assert "kb-method-a" in prompt
    assert "方法 A 资料" in prompt
    assert "folder-a" in prompt
    assert "实验/变工况" in prompt
    assert "kb-method-b" in prompt
    assert "方法 B 资料" in prompt
    assert "必须生成 2 个" in prompt


@pytest.mark.asyncio
async def test_research_scope_is_validated_before_planning(monkeypatch, tmp_path: Path):
    init_database()
    workspace = Workspace.open(str(tmp_path))
    planner_called = False

    async def forbidden_planner(_run_id: str) -> None:
        nonlocal planner_called
        planner_called = True

    monkeypatch.setattr("app.features.research.scheduler.create_plan", forbidden_planner)
    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"研究预检-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="research-test",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name="待归档研究项目",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        session.add(conversation)
        session.flush()
        user = Message(conversation_id=conversation.id, role="user", content="核查范围")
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
            scope_json=RunScopeSnapshot().model_dump_json(),
            workspace_root=str(workspace.root),
        )
        session.add(run)
        session.flush()
        project.archived_at = utcnow()
        session.commit()
        ids = run.id, assistant.id, conversation.id, project.id, profile.id

    with pytest.raises(ScopeError, match="已归档"):
        await process_research_run(ids[0])

    assert planner_called is False
    with SessionLocal() as session:
        run = session.get(ConversationRun, ids[0])
        assistant = session.get(Message, ids[1])
        assert run.status == "queued"
        assert run.stage == "queued"
        assert assistant.status == "queued"
        session.delete(run)
        session.execute(delete(Message).where(Message.conversation_id == ids[2]))
        session.execute(delete(Conversation).where(Conversation.id == ids[2]))
        session.execute(delete(Project).where(Project.id == ids[3]))
        session.execute(delete(ModelProfile).where(ModelProfile.id == ids[4]))
        session.commit()


@pytest.mark.asyncio
async def test_researcher_runs_code_only_when_rag_is_failed(
    monkeypatch, tmp_path: Path
):
    from app.runtime.rag_runtime import rag_runtime

    init_database()
    workspace = Workspace.open(str(tmp_path))
    observed: dict[str, object] = {}

    async def forbidden_rag_wait() -> None:
        raise AssertionError("零知识范围不应等待 RAG")

    async def fake_tool_loop(_client, state, runtime, _context, **_kwargs):
        observed["tools"] = runtime.registry.names
        observed["prompt"] = state.initial_messages[-1]["content"]
        state.citations = [
            {
                "source_type": "code",
                "workspace_id": workspace.workspace_id,
                "path": "src/service.py",
                "start_line": 1,
                "end_line": 2,
                "locator": "L1-L2",
                "excerpt": "def answer():\n    return 42",
                "content_hash": "abc123",
                "evidence_id": "E1",
            }
        ]
        return ToolLoopOutcome(
            state,
            "代码证据 [E1] 已覆盖步骤目标。",
            state.initial_messages,
            terminated_by_tool="submit_research_step",
            stop_reason="terminal_tool",
        )

    monkeypatch.setattr(rag_runtime, "_state", "failed")
    monkeypatch.setattr(rag_runtime, "wait_ready", forbidden_rag_wait)
    monkeypatch.setattr("app.features.research.researcher.run_tool_loop", fake_tool_loop)

    with SessionLocal() as session:
        profile = ModelProfile(
            name=f"零知识研究-{uuid4()}",
            kind="chat",
            provider="deepseek",
            base_url="https://api.example.test",
            model="research-test",
            context_window=64_000,
            max_output_tokens=4_000,
        )
        project = Project(
            name="代码研究项目",
            root_path=str(workspace.root),
            root_key=str(workspace.root).casefold(),
        )
        session.add_all([profile, project])
        session.flush()
        conversation = Conversation(project_id=project.id, chat_profile_id=profile.id)
        session.add(conversation)
        session.flush()
        user = Message(conversation_id=conversation.id, role="user", content="核查实现")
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
            status="running",
            stage="researching",
            model_profile_id=profile.id,
            scope_json=RunScopeSnapshot().model_dump_json(),
            workspace_root=str(workspace.root),
            max_tool_calls=4,
        )
        session.add(run)
        session.flush()
        step = ResearchStep(
            run_id=run.id,
            step_key="step_1",
            position=1,
            title="核查项目实现证据",
            acceptance_criteria="找到项目代码中的直接证据",
            status="running",
        )
        session.add(step)
        session.commit()
        ids = run.id, step.id, conversation.id, project.id, profile.id

    await research_step(ids[1], 4)

    assert observed["tools"] == {
        "inspect_repository",
        "search_code",
        "read_file",
        "git_diff",
        "submit_research_step",
    }
    assert "本轮没有可用知识库" in str(observed["prompt"])
    with SessionLocal() as session:
        step = session.get(ResearchStep, ids[1])
        assert step.status == "reviewing"
        assert json.loads(step.evidence_json)[0]["path"] == "src/service.py"
        session.execute(delete(RunEvent).where(RunEvent.run_id == ids[0]))
        session.execute(delete(ResearchStep).where(ResearchStep.run_id == ids[0]))
        session.execute(delete(ConversationRun).where(ConversationRun.id == ids[0]))
        session.execute(delete(Message).where(Message.conversation_id == ids[2]))
        session.execute(delete(Conversation).where(Conversation.id == ids[2]))
        session.execute(delete(Project).where(Project.id == ids[3]))
        session.execute(delete(ModelProfile).where(ModelProfile.id == ids[4]))
        session.commit()
