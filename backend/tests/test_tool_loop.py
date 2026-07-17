import json

import pytest
from pydantic import BaseModel, Field

from app.features.chat.tool_finalizer import write_incomplete_answer
from app.runtime.tool_artifacts import render_tool_payload
from app.runtime.tool_contracts import (
    DisplayField,
    InvokedTool,
    ToolContext,
    ToolRegistry,
    ToolResult,
    ToolSpec,
)
from app.runtime.tool_loop import run_tool_loop
from app.runtime.tool_runtime import ToolRuntime
from app.runtime.tool_state import ToolLoopState
from tests.tool_runtime_support import FakeRuntime, fake_spec, tool_context


def test_tool_context_only_carries_orchestration_state():
    assert set(ToolContext.__dataclass_fields__) == {
        "run_id",
        "step_id",
        "call_id",
        "progress_sink",
        "preflight",
    }


def test_tool_payload_truncation_keeps_valid_complete_entries():
    content = render_tool_payload(
        {
            "evidence": [
                {"evidence_id": "E1", "excerpt": "第一条完整证据"},
                {"evidence_id": "E2", "excerpt": "第二条完整证据"},
            ],
        },
        summary="证据投影",
        artifact_path="",
        max_tokens=50,
    )
    payload = json.loads(content)
    assert all(set(item) == {"evidence_id", "excerpt"} for item in payload["evidence"])


@pytest.mark.asyncio
async def test_required_first_tool_names_reject_an_unrelated_tool():
    class Registry:
        @staticmethod
        def definitions(**_kwargs):
            return [{"type": "function", "function": {"name": "inspect_repository"}}]

        @staticmethod
        def get(_name):
            return fake_spec()

    class Invoker:
        registry = Registry()

    class Client:
        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call-1",
                        "function": {
                            "name": "inspect_repository",
                            "arguments": "{}",
                        },
                    }
                ],
            }, {}

    activities = []

    async def observe(activity):
        activities.append((activity.call_id, activity.phase, activity.counts_toward_budget))

    with pytest.raises(RuntimeError, match="要求的工具"):
        await run_tool_loop(
            Client(),
            ToolLoopState([{"role": "user", "content": "限定知识库范围"}]),
            FakeRuntime(Invoker()),
            tool_context(),
            max_rounds=1,
            max_tool_calls=1,
            max_output_tokens=1000,
            max_tool_result_tokens=1000,
            max_context_tokens=100_000,
            thinking_effort="off",
            observer=observe,
            tool_policy="required",
            required_first_tool_names=frozenset({"search_knowledge_base"}),
        )


class RequiredKnowledgeInput(BaseModel):
    query: str = Field(min_length=1)


async def _unused_tool(_context, _value):
    return ToolResult({}, "unused")


def _required_registry() -> ToolRegistry:
    return ToolRegistry(
        [
            ToolSpec(
                "search_knowledge",
                "搜索知识库",
                "",
                RequiredKnowledgeInput,
                _unused_tool,
                lambda _value: [],
            ),
            ToolSpec(
                "inspect_repository",
                "检查仓库",
                "",
                RequiredKnowledgeInput,
                _unused_tool,
                lambda _value: [],
            ),
        ]
    )


@pytest.mark.asyncio
async def test_required_first_tool_rejects_invalid_parameters_and_hides_other_tools():
    offered_names = []

    class Client:
        @staticmethod
        async def tool_decision_with_usage(_messages, tools, **_kwargs):
            offered_names.extend(item["function"]["name"] for item in tools)
            return {
                "tool_calls": [
                    {
                        "id": "invalid-required",
                        "function": {"name": "search_knowledge", "arguments": "{}"},
                    }
                ]
            }, {}

    async def observe(_activity):
        return None

    with pytest.raises(RuntimeError, match="未有效调用"):
        await run_tool_loop(
            Client(),
            ToolLoopState([{"role": "user", "content": "限定知识库范围"}]),
            ToolRuntime(_required_registry()),
            tool_context(),
            max_rounds=1,
            max_tool_calls=2,
            max_output_tokens=1000,
            max_tool_result_tokens=1000,
            max_context_tokens=100_000,
            thinking_effort="off",
            observer=observe,
            tool_policy="required",
            required_first_tool_names=frozenset({"search_knowledge"}),
        )

    assert offered_names == ["search_knowledge"]


@pytest.mark.asyncio
async def test_required_first_tool_keeps_valid_knowledge_call_from_a_mixed_batch():
    class Client:
        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            arguments = json.dumps({"query": "valid"})
            return {
                "tool_calls": [
                    {
                        "id": "workspace-first",
                        "function": {
                            "name": "inspect_repository",
                            "arguments": arguments,
                        },
                    },
                    {
                        "id": "knowledge-second",
                        "function": {
                            "name": "search_knowledge",
                            "arguments": arguments,
                        },
                    },
                ]
            }, {}

    activities = []

    async def observe(activity):
        activities.append(activity)

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "限定知识库范围"}]),
        ToolRuntime(_required_registry()),
        tool_context(),
        max_rounds=1,
        max_tool_calls=2,
        max_output_tokens=1000,
        max_tool_result_tokens=1000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        tool_policy="required",
        required_first_tool_names=frozenset({"search_knowledge"}),
    )

    assert result.stop_reason == "round_limit"
    assert any(
        item.phase == "failed" and item.tool_name == "inspect_repository" for item in activities
    )
    assert any(
        item.phase == "finished" and item.tool_name == "search_knowledge" for item in activities
    )


@pytest.mark.asyncio
async def test_tool_result_budget_reserves_visible_space_for_later_calls():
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
        async def invoke_many(_session_factory, _context, calls):
            marker = calls[0][1]["marker"]
            return [
                InvokedTool(
                    "search",
                    "搜索知识库",
                    [],
                    ToolResult({"values": [marker] * 40}, "返回长结果"),
                )
            ]

    class Client:
        calls = 0
        final_messages = []

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            marker = f"result-{self.calls}"
            return (
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"call-{self.calls}",
                            "function": {
                                "name": "search",
                                "arguments": json.dumps({"marker": marker}),
                            },
                        }
                    ],
                },
                {},
            )

        async def complete_with_usage(self, messages, **_kwargs):
            self.final_messages = messages
            return "完成", {}

    async def observe(_activity):
        return None

    client = Client()
    outcome = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "连续检索"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=4,
        max_tool_calls=4,
        max_output_tokens=1000,
        max_tool_result_tokens=100,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    final_context = json.dumps(outcome.messages, ensure_ascii=False)
    assert all(f"result-{index}" in final_context for index in range(1, 5))


@pytest.mark.asyncio
async def test_tool_loop_can_limit_each_model_round_to_one_call():
    executed = []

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
        async def invoke_many(_session_factory, _context, calls):
            query = calls[0][1]["query"]
            executed.append(query)
            return [InvokedTool("search", "搜索知识库", [], ToolResult({}, query))]

    class Client:
        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            return (
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "function": {
                                "name": "search",
                                "arguments": json.dumps({"query": "first"}),
                            },
                        },
                        {
                            "id": "call-2",
                            "function": {
                                "name": "search",
                                "arguments": json.dumps({"query": "second"}),
                            },
                        },
                    ],
                },
                {},
            )

        @staticmethod
        async def complete_with_usage(_messages, **_kwargs):
            return "完成", {}

    activities = []

    async def observe(activity):
        activities.append((activity.call_id, activity.phase, activity.counts_toward_budget))

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "按顺序检索"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=1,
        max_tool_calls=2,
        max_output_tokens=1000,
        max_tool_result_tokens=100,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        max_calls_per_round=1,
    )

    assert executed == ["first"]
    assert result.tool_calls_used == 1
    assert result.tool_current_tokens > 0
    assert ("call-2", "planned", True) in activities
    assert ("call-2", "failed", False) in activities
    assistant_call = next(message for message in result.messages if message["role"] == "assistant")
    assert [call["id"] for call in assistant_call["tool_calls"]] == ["call-1"]


@pytest.mark.asyncio
async def test_tool_limit_forces_final_answer_with_existing_evidence():
    class Registry:
        @staticmethod
        def definitions(**_kwargs):
            return [{"type": "function", "function": {"name": "search"}}]

        @staticmethod
        def get(_name):
            return fake_spec()

        has_budget_exempt_tools = False

    class Invoker:
        registry = Registry()

        @staticmethod
        async def invoke_many(_session_factory, _context, _calls):
            citation = {
                "document_id": "doc-1",
                "document_name": "资料.pdf",
                "chunk_id": "chunk-1",
                "page": 3,
            }
            return [
                InvokedTool(
                    "search",
                    "搜索知识库",
                    [DisplayField("检索词", "测试")],
                    ToolResult({"results": [citation]}, "找到 1 条证据", citations=[citation]),
                )
            ]

    class Client:
        final_messages = []
        final_kwargs = {}

        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            return (
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "function": {
                                "name": "search",
                                "arguments": json.dumps({"query": "测试"}),
                            },
                        }
                    ],
                },
                {"input_tokens": 10, "output_tokens": 5},
            )

        async def complete_with_usage(self, messages, **_kwargs):
            self.final_messages = messages
            self.final_kwargs = _kwargs
            return "基于已有证据作答 [E1]。", {"input_tokens": 8, "output_tokens": 4}

    activities = []

    async def observe(activity):
        activities.append(activity.phase)

    client = Client()
    result = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "测试"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=4,
        max_tool_calls=1,
        max_output_tokens=1000,
        max_tool_result_tokens=1000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert result.tool_calls_used == 1
    assert result.stop_reason == "budget_exhausted"
    assert result.content == ""
    result = await write_incomplete_answer(
        client,
        result,
        {
            "user_goal": "测试",
            "stop": {"reason": "budget_exhausted"},
            "evidence": [{"evidence_id": "E1", "excerpt": "已有证据"}],
        },
        1000,
    )
    assert result.content == "基于已有证据作答 [E1]。"
    assert activities == ["planned", "started", "finished"]
    assert "E1" in json.dumps(client.final_messages, ensure_ascii=False)
    assert {message["role"] for message in client.final_messages} == {"system", "user"}
    assert "tool_calls" not in json.dumps(client.final_messages, ensure_ascii=False)
    assert "投影执行账本" in client.final_messages[0]["content"]
    assert client.final_kwargs["thinking_enabled"] is False
    assert client.final_kwargs["thinking_effort"] == "off"
