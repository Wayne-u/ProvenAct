import pytest

from app.runtime.tools.contracts import InvokedTool, ToolResult
from app.runtime.tools.loop import run_tool_loop
from app.runtime.tools.state import ToolLoopState
from tests.tool_runtime_support import FakeRuntime, fake_spec, tool_context


async def _observe(_activity):
    return None


@pytest.mark.asyncio
async def test_research_loop_stops_after_repeated_evidence_calls_add_nothing_new():
    citation = {
        "document_id": "doc-1",
        "document_name": "资料.pdf",
        "chunk_id": "chunk-1",
        "page": 3,
    }

    class Registry:
        has_budget_exempt_tools = False

        @staticmethod
        def definitions(**_kwargs):
            return [{"type": "function", "function": {"name": "search"}}]

        @staticmethod
        def get(_name):
            return fake_spec(result_kind="evidence")

    class Invoker:
        registry = Registry()

        @staticmethod
        async def invoke_many(_session_factory, _context, _calls):
            return [
                InvokedTool(
                    "search",
                    "搜索知识库",
                    [],
                    ToolResult(
                        {"results": [citation]},
                        "找到重复证据",
                        citations=[dict(citation)],
                    ),
                )
            ]

    class Client:
        calls = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            return (
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"call-{self.calls}",
                            "function": {"name": "search", "arguments": "{}"},
                        }
                    ],
                },
                {},
            )

    seen = set()
    stalled = 0

    def after_tool(invoked, _state, *_transition):
        nonlocal stalled
        current = {item["chunk_id"] for item in invoked.result.citations}
        if current - seen:
            seen.update(current)
            stalled = 0
        else:
            stalled += 1
        return "evidence_stalled" if stalled >= 2 else None

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "研究问题"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=8,
        max_tool_calls=8,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=_observe,
        after_tool=after_tool,
    )

    assert result.tool_calls_used == 3
    assert result.stop_reason == "policy_stop"
    assert result.stop_detail == "evidence_stalled"
    assert result.content == ""


@pytest.mark.asyncio
async def test_terminal_tool_returns_content_separately_from_its_status():
    class Registry:
        has_budget_exempt_tools = True

        @staticmethod
        def definitions(**_kwargs):
            return [{"type": "function", "function": {"name": "submit"}}]

        @staticmethod
        def get(_name):
            return fake_spec(budget_cost=0, result_kind="control")

    class Invoker:
        registry = Registry()

        @staticmethod
        async def invoke_many(_session_factory, _context, _calls):
            return [
                InvokedTool(
                    "submit",
                    "提交研究步骤",
                    [],
                    ToolResult(
                        {"outcome": "completed"},
                        "提交评审",
                        terminal_content="完整研究结论",
                        terminal=True,
                    ),
                )
            ]

    class Client:
        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            return (
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "function": {"name": "submit", "arguments": "{}"},
                        }
                    ],
                },
                {},
            )

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "完成研究"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=1,
        max_tool_calls=0,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=_observe,
        tool_choice="required",
        tool_policy="required",
    )

    assert result.content == "完整研究结论"
    assert result.terminated_by_tool == "submit"
    assert result.stop_reason == "terminal_tool"
