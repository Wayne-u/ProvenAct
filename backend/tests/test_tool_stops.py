import json

import pytest

from app.runtime.tools.contracts import InvokedTool, ToolResult
from app.runtime.tools.loop import run_tool_loop
from app.runtime.tools.state import ToolLoopState
from tests.tool_runtime_support import FakeRuntime, fake_spec, tool_context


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
                    ToolResult({"results": [citation]}, "找到重复证据", citations=[dict(citation)]),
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

        async def complete_with_usage(self, _messages, **_kwargs):
            return "现有证据未能继续扩展，提交具体缺口。", {}

    async def observe(_activity):
        return None

    client = Client()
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
        client,
        ToolLoopState([{"role": "user", "content": "研究问题"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=8,
        max_tool_calls=8,
        max_output_tokens=1000,
        max_tool_result_tokens=1000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        after_tool=after_tool,
    )

    assert result.tool_calls_used == 3
    assert result.stop_reason == "policy_stop"
    assert result.stop_detail == "evidence_stalled"
    assert client.calls == 3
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

    async def observe(_activity):
        return None

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "完成研究"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=1,
        max_tool_calls=0,
        max_output_tokens=1000,
        max_tool_result_tokens=1000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        tool_choice="required",
        tool_policy="required",
    )

    assert result.content == "完整研究结论"
    assert result.terminated_by_tool == "submit"
    assert result.stop_reason == "terminal_tool"


@pytest.mark.asyncio
async def test_budget_finalization_does_not_force_a_budget_exempt_submit_call():
    class Registry:
        has_budget_exempt_tools = True

        @staticmethod
        def definitions(**_kwargs):
            return [
                {"type": "function", "function": {"name": "search"}},
                {"type": "function", "function": {"name": "submit"}},
            ]

        @staticmethod
        def get(name):
            return fake_spec(
                budget_cost=1 if name == "search" else 0,
                result_kind="text" if name == "search" else "control",
            )

    class Invoker:
        registry = Registry()

        @staticmethod
        async def invoke_many(_session_factory, _context, _calls):
            return [InvokedTool("search", "搜索", [], ToolResult({}, "完成"))]

    class Client:
        decisions = 0
        finalizations = 0

        async def tool_decision_with_usage(self, _messages, tools, **_kwargs):
            self.decisions += 1
            if self.decisions == 2:
                assert tools == []
                return {"content": "达到预算后的证据摘要", "tool_calls": []}, {}
            return (
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "function": {"name": "search", "arguments": "{}"},
                        }
                    ],
                },
                {},
            )

        async def complete_with_usage(self, _messages, **_kwargs):
            self.finalizations += 1
            return "达到预算后的证据摘要", {}

    async def observe(_activity):
        return None

    client = Client()
    result = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "研究问题"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=3,
        max_tool_calls=1,
        max_output_tokens=1000,
        max_tool_result_tokens=1000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert client.decisions == 2
    assert result.stop_reason == "completed"
    assert result.terminated_by_tool == ""
    assert result.content == "达到预算后的证据摘要"
    assert client.finalizations == 0


@pytest.mark.asyncio
async def test_disallowed_new_call_after_cached_reads_reports_budget_exhausted():
    class Params:
        def __init__(self, values):
            self.values = values

        def model_dump(self, **_kwargs):
            return self.values

    class Spec:
        name = "search"
        budget_cost = 1
        result_kind = "text"
        effect = "read_only"
        cache_scope = "run"
        cache_resolver = None
        cache_aggregator = None
        exclusive_round = False

        @staticmethod
        def validate(arguments):
            return Params(arguments)

    class Registry:
        has_budget_exempt_tools = True

        @staticmethod
        def definitions(**_kwargs):
            return [{"type": "function", "function": {"name": "search"}}]

        @staticmethod
        def get(_name):
            return Spec()

    class Invoker:
        registry = Registry()

        @staticmethod
        async def invoke_many(_session_factory, _context, _calls):
            return [InvokedTool("search", "搜索", [], ToolResult({}, "已获取证据"))]

    class Client:
        decisions = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.decisions += 1
            return (
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"call-{self.decisions}",
                            "function": {
                                "name": "search",
                                "arguments": json.dumps({"query": f"query-{self.decisions}"}),
                            },
                        }
                    ],
                },
                {},
            )

        @staticmethod
        async def complete_with_usage(_messages, **_kwargs):
            return "预算耗尽后的摘要", {}

    async def observe(_activity):
        return None

    client = Client()
    result = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "研究问题"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=3,
        max_tool_calls=1,
        max_output_tokens=1000,
        max_tool_result_tokens=1000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert client.decisions == 3
    assert result.stop_reason == "budget_exhausted"
    assert result.stop_detail == "final_answer_requested_tool"
    assert result.content == ""
    assert result.tool_calls_used == 1
    assert len(result.state.groups) == 3


@pytest.mark.asyncio
async def test_budget_finalization_corrects_one_tool_protocol_violation():
    class Registry:
        has_budget_exempt_tools = False

        @staticmethod
        def definitions(**_kwargs):
            return [{"type": "function", "function": {"name": "search"}}]

        @staticmethod
        def get(_name):
            return fake_spec()

    class Invoker:
        registry = Registry()

        @staticmethod
        async def invoke_many(_session_factory, _context, _calls):
            return [InvokedTool("search", "搜索", [], ToolResult({}, "完成"))]

    class Client:
        calls = 0

        async def tool_decision_with_usage(self, messages, _tools, **_kwargs):
            self.calls += 1
            if self.calls < 3:
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"call-{self.calls}",
                            "function": {"name": "search", "arguments": "{}"},
                        }
                    ],
                }, {}
            failure = next(message for message in reversed(messages) if message["role"] == "tool")
            assert "工具阶段已结束" in json.loads(failure["content"])["reason"]
            return {"content": "已完成阶段目标，下一轮继续。", "tool_calls": []}, {}

    activities = []

    async def observe(activity):
        activities.append(activity)

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "实现项目"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=3,
        max_tool_calls=1,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert result.stop_reason == "completed"
    assert result.content == "已完成阶段目标，下一轮继续。"
    assert result.tool_calls_used == 1
    rejected = [item for item in activities if item.call_id == "call-2"]
    assert [item.phase for item in rejected] == ["planned", "failed"]
    assert rejected[-1].counts_toward_budget is False


@pytest.mark.asyncio
async def test_required_policy_rejects_a_first_response_without_tool_call():
    class Registry:
        has_budget_exempt_tools = False

        @staticmethod
        def definitions(**_kwargs):
            return [{"type": "function", "function": {"name": "search"}}]

    class Invoker:
        registry = Registry()

    class Client:
        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            return {"content": "未检索就回答", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    with pytest.raises(RuntimeError, match="首轮调用工具"):
        await run_tool_loop(
            Client(),
            ToolLoopState([{"role": "user", "content": "限定范围问题"}]),
            FakeRuntime(Invoker()),
            tool_context(),
            max_rounds=2,
            max_tool_calls=2,
            max_output_tokens=1000,
            max_tool_result_tokens=1000,
            max_context_tokens=100_000,
            thinking_effort="off",
            observer=observe,
            tool_policy="required",
        )


@pytest.mark.asyncio
async def test_auto_policy_accepts_a_direct_answer_with_available_tools():
    class Registry:
        has_budget_exempt_tools = False

        @staticmethod
        def definitions(**_kwargs):
            return [{"type": "function", "function": {"name": "search"}}]

    class Invoker:
        registry = Registry()

    class Client:
        @staticmethod
        async def tool_decision_with_usage(_messages, tools, **_kwargs):
            assert tools
            return {"content": "直接回答", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "请把上文改写得更简短"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=2,
        max_tool_calls=2,
        max_output_tokens=1000,
        max_tool_result_tokens=1000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        tool_policy="auto",
    )
    assert result.content == "直接回答"
