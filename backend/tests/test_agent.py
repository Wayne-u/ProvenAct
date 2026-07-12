from pathlib import Path

from app.features.agent.prompts import SYSTEM_PROMPT
from app.features.agent.runner import _parse_plan
from app.features.agent import tools as agent_tools
import pytest

from app.features.agent.tools import TOOL_MODELS, ToolInputError, execute_tool, tool_definitions
from app.features.auth import service as auth_service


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
