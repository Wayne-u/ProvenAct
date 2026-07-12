from pathlib import Path
import json

from app.features.agent.prompts import SYSTEM_PROMPT
from app.features.agent.runner import _compact_agent_messages, _parse_plan
from app.features.agent import tools as agent_tools
import pytest

from app.features.agent.tools import TOOL_MODELS, ToolInputError, execute_tool, tool_definitions
from app.features.auth import service as auth_service
from app.database import SessionLocal, init_database
from app.features.agent.models import AgentTask
from app.models import (
    Document,
    DocumentFolder,
    DocumentFolderMembership,
    KnowledgeBase,
    ModelProfile,
    User,
)
from sqlalchemy import select


def test_agent_tools_are_explicit_read_only_whitelist():
    names = {item["function"]["name"] for item in tool_definitions()}
    assert names == set(TOOL_MODELS)
    assert "run_shell" not in names
    assert "browse_web" not in names
    assert "不可信数据" in SYSTEM_PROMPT
    assert "隐藏思维过程" in SYSTEM_PROMPT


def test_agent_plan_requires_explicit_json_steps():
    plan = _parse_plan(
        '```json\n["比较 TPSN 的同步精度", "分析 RBS 的误差来源", "归纳两者可验证的改进空间"]\n```'
    )
    assert len(plan) == 3
    object_plan = _parse_plan(
        '{"steps": [{"step": "提取晶振误差校准方法"}, {"step": "比较不同温度补偿方案"}, {"step": "总结校准精度与局限"}]}'
    )
    assert object_plan[0] == "提取晶振误差校准方法"
    with pytest.raises(RuntimeError, match="3 至 6"):
        _parse_plan('["检索资料"]')


def test_agent_working_memory_is_compacted_for_local_model():
    task = type(
        "TaskStub",
        (),
        {
            "evidence_json": json.dumps(
                [{"document_name": "手册", "page": 3, "section": "启动", "excerpt": "步骤" * 500}]
            )
        },
    )()
    profile = type("ProfileStub", (), {"context_window": 12000})()
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "objective"},
    ]
    for index in range(30):
        messages.extend(
            [
                {"role": "user", "content": f"step {index}" + "资料" * 1000},
                {"role": "assistant", "content": "分析" * 1000},
            ]
        )
    compacted = _compact_agent_messages(messages, task, profile)
    assert compacted[:2] == messages[:2]
    assert len(compacted) < len(messages)
    assert any("研究覆盖表" in item.get("content", "") for item in compacted)


def test_initial_credential_cleanup_failure_is_nonfatal(monkeypatch):
    def denied(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "unlink", denied)
    auth_service._remove_initial_credentials()


@pytest.mark.asyncio
async def test_invalid_tool_arguments_are_recoverable():
    with pytest.raises(ToolInputError, match="max_results.*less than or equal to 12"):
        await execute_tool(
            None, None, "search_knowledge_base", {"query": "时间同步", "max_results": 15}
        )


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
            name="范围外资料.md",
            source_type="file",
            stored_path="scope-test.md",
            sha256="scope-test-document",
            mime_type="text/markdown",
            status="succeeded",
        )
        session.add(document)
        session.flush()
        session.add(DocumentFolderMembership(document_id=document.id, folder_id=blocked.id))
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


@pytest.mark.asyncio
async def test_agent_rejects_citation_only_report():
    with pytest.raises(ToolInputError, match="不能只提交引用清单"):
        await execute_tool(
            None,
            None,
            "finish_report",
            {
                "content": "## 引用清单\n\n" + "[1] 文献\n" * 30,
                "citations": [{"document_id": "doc-1", "page": 1}],
            },
        )


@pytest.mark.asyncio
async def test_agent_deduplicates_report_citations(monkeypatch):
    document = type("DocumentStub", (), {"id": "doc-1", "name": "文献一"})()
    monkeypatch.setattr(agent_tools, "_document", lambda *_args: document)
    result, citations = await execute_tool(
        None,
        None,
        "finish_report",
        {
            "content": "## 综合结论\n\n"
            + "研究结论。" * 80
            + "\n\n#### **引用清单**\n\n[1] 旧清单",
            "citations": [
                {"document_id": "doc-1", "page": 1},
                {"document_id": "doc-1", "page": 1},
            ],
        },
    )
    assert len(citations) == 1
    assert result["content"].count("## 引用清单") == 1
    assert "旧清单" not in result["content"]
