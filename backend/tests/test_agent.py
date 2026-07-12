from pathlib import Path

from app.features.agent.prompts import SYSTEM_PROMPT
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


def test_initial_credential_cleanup_failure_is_nonfatal(monkeypatch):
    def denied(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "unlink", denied)
    auth_service._remove_initial_credentials()


@pytest.mark.asyncio
async def test_invalid_tool_arguments_are_recoverable():
    with pytest.raises(ToolInputError, match="max_results.*less than or equal to 12"):
        await execute_tool(None, None, "search_knowledge_base", {"query": "时间同步", "max_results": 15})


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
