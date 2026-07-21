import json

import pytest
from pydantic import BaseModel, Field

from app.runtime.tools.artifacts import render_tool_payload
from app.runtime.tools.audit import tool_execution_id
from app.runtime.tools.contracts import (
    DisplayField,
    InvokedTool,
    ToolContext,
    ToolRegistry,
    ToolResult,
    ToolSpec,
)
from app.runtime.tools.loop import run_tool_loop
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import ToolLoopState
from app.features.chat.runs.tool_session import verification_tool_gate
from tests.tool_runtime_support import FakeRuntime, fake_spec, tool_context


def test_tool_context_only_carries_orchestration_state():
    assert set(ToolContext.__dataclass_fields__) == {
        "run_id",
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


def _completed_call_group(index: int, name: str) -> dict:
    call_id = f"call-{index}"
    arguments = '{"command":"git diff --check"}' if name == "shell" else "{}"
    return {
        "assistant": {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": call_id,
                    "function": {"name": name, "arguments": arguments},
                }
            ],
        },
        "results": [{"role": "tool", "tool_call_id": call_id, "content": "{}"}],
        "context_keys": [],
        "kind": "file_change" if name == "edit_file" else "execution",
    }


def test_verification_gate_counts_edits_after_the_latest_shell():
    state = ToolLoopState([{"role": "user", "content": "实现项目"}])
    state.groups = [_completed_call_group(index, "edit_file") for index in range(5)]

    gate = verification_tool_gate(state)

    assert gate is not None
    assert gate.required_names == frozenset({"shell"})
    state.groups.append(_completed_call_group(6, "shell"))
    assert verification_tool_gate(state) is None


def test_verification_gate_does_not_accept_shell_file_mutation():
    state = ToolLoopState([{"role": "user", "content": "实现项目"}])
    state.groups = [_completed_call_group(index, "edit_file") for index in range(5)]
    mutation = _completed_call_group(6, "shell")
    mutation["assistant"]["tool_calls"][0]["function"]["arguments"] = (
        '{"command":"Remove-Item src/old.cpp"}'
    )
    state.groups.append(mutation)

    assert verification_tool_gate(state) is not None


@pytest.mark.asyncio
async def test_tool_gate_requires_shell_then_restores_all_definitions():
    class EmptyInput(BaseModel):
        pass

    class ShellInput(BaseModel):
        command: str

    async def invoke(_context, _value):
        return ToolResult({"exit_code": 0}, "验证完成")

    registry = ToolRegistry(
        [
            ToolSpec("edit_file", "编辑", "编辑", EmptyInput, invoke, lambda _value: []),
            ToolSpec(
                "shell",
                "终端",
                "验证",
                ShellInput,
                invoke,
                lambda _value: [],
                result_kind="execution",
            ),
        ]
    )

    class Client:
        calls = 0

        async def tool_decision_with_usage(self, messages, tools, **kwargs):
            self.calls += 1
            names = {item["function"]["name"] for item in tools}
            if self.calls == 1:
                assert names == {"shell"}
                assert kwargs["tool_choice"] == "required"
                assert "必须调用 shell" in messages[-1]["content"]
                return {
                    "content": "先验证已有修改。",
                    "tool_calls": [
                        {
                            "id": "verify",
                            "function": {
                                "name": "shell",
                                "arguments": '{"command":"git diff --check"}',
                            },
                        }
                    ],
                }, {}
            assert names == {"edit_file", "shell"}
            return {"content": "验证完成", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    state = ToolLoopState([{"role": "user", "content": "实现项目"}])
    state.groups = [_completed_call_group(index, "edit_file") for index in range(5)]
    result = await run_tool_loop(
        Client(),
        state,
        ToolRuntime(registry),
        tool_context(),
        max_rounds=2,
        max_tool_calls=10,
        max_output_tokens=1_000,
        max_tool_result_tokens=20_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        tool_gate=verification_tool_gate,
    )

    assert result.stop_reason == "completed"
    assert result.state.groups[-1]["kind"] == "execution"


@pytest.mark.asyncio
async def test_tool_gate_returns_disallowed_call_as_correctable_failure():
    class EmptyInput(BaseModel):
        pass

    class ShellInput(BaseModel):
        command: str

    invoked = []

    async def invoke(_context, _value):
        invoked.append(True)
        return ToolResult({"exit_code": 0}, "验证完成")

    registry = ToolRegistry(
        [
            ToolSpec("edit_file", "编辑", "编辑", EmptyInput, invoke, lambda _value: []),
            ToolSpec(
                "shell",
                "终端",
                "验证",
                ShellInput,
                invoke,
                lambda _value: [],
                result_kind="execution",
            ),
        ]
    )

    class Client:
        calls = 0

        async def tool_decision_with_usage(self, messages, _tools, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return {
                    "content": "继续编辑。",
                    "tool_calls": [
                        {
                            "id": "blocked-edit",
                            "function": {"name": "edit_file", "arguments": "{}"},
                        }
                    ],
                }, {}
            if self.calls == 2:
                failure_message = next(
                    message for message in reversed(messages) if message["role"] == "tool"
                )
                failure = json.loads(failure_message["content"])
                assert failure["status"] == "failed"
                assert "只允许执行验证工具" in failure["reason"]
                return {
                    "content": "改为验证。",
                    "tool_calls": [
                        {
                            "id": "verify",
                            "function": {
                                "name": "shell",
                                "arguments": '{"command":"cmake --build build"}',
                            },
                        }
                    ],
                }, {}
            return {"content": "验证完成", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    state = ToolLoopState([{"role": "user", "content": "实现项目"}])
    state.groups = [_completed_call_group(index, "edit_file") for index in range(5)]
    result = await run_tool_loop(
        Client(),
        state,
        ToolRuntime(registry),
        tool_context(),
        max_rounds=3,
        max_tool_calls=10,
        max_output_tokens=1_000,
        max_tool_result_tokens=20_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        tool_gate=verification_tool_gate,
    )

    assert result.stop_reason == "completed"
    assert len(invoked) == 1
    assert result.tool_calls_used == 2


@pytest.mark.asyncio
async def test_artifact_result_exposes_its_real_execution_id_to_the_model():
    class EmptyInput(BaseModel):
        pass

    async def read(_context, _value):
        return ToolResult(
            {"path": "large.txt"},
            "大型结果已保存",
            artifact_path="runs/test-run/tools/large.json",
        )

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("read", "读取", "读取", EmptyInput, read, lambda _value: [])])
    )

    class Client:
        calls = 0
        final_messages = []

        async def tool_decision_with_usage(self, messages, _tools, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return {
                    "content": "读取大型结果。",
                    "tool_calls": [
                        {
                            "id": "large-call",
                            "function": {"name": "read", "arguments": "{}"},
                        }
                    ],
                }, {}
            self.final_messages = messages
            return {"content": "完成", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    client = Client()
    await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "读取"}]),
        runtime,
        tool_context(),
        max_rounds=2,
        max_tool_calls=2,
        max_output_tokens=1_000,
        max_tool_result_tokens=2_500,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    tool_message = next(message for message in client.final_messages if message["role"] == "tool")
    payload = json.loads(tool_message["content"])
    assert payload["execution_id"] == tool_execution_id("test-run", "large-call")


@pytest.mark.asyncio
async def test_empty_decision_reports_reasoning_output_limit():
    class Client:
        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            return {"content": "", "tool_calls": []}, {
                "finish_reason": "length",
                "output_tokens": 10_000,
                "reasoning_tokens": 10_000,
            }

    async def observe(_activity):
        return None

    with pytest.raises(
        RuntimeError,
        match=r"模型推理达到输出上限.*output_tokens=10000.*reasoning_tokens=10000",
    ):
        await run_tool_loop(
            Client(),
            ToolLoopState([{"role": "user", "content": "构建项目"}]),
            ToolRuntime(ToolRegistry([])),
            tool_context(),
            max_rounds=1,
            max_tool_calls=1,
            max_output_tokens=10_000,
            max_tool_result_tokens=1_000,
            max_context_tokens=100_000,
            thinking_effort="high",
            observer=observe,
        )


@pytest.mark.asyncio
async def test_truncated_tool_json_gets_one_smaller_retry():
    class Client:
        calls = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 2:
                return {"content": "已拆成较小文件。", "tool_calls": []}, {"finish_reason": "stop"}
            return {
                "content": "准备写入完整文件。",
                "tool_calls": [
                    {
                        "id": "truncated-edit",
                        "function": {
                            "name": "edit_file",
                            "arguments": '{"path":"simulator.py","content":"unterminated',
                        },
                    }
                ],
            }, {"finish_reason": "length", "output_tokens": 6_000}

    activities = []

    async def observe(activity):
        activities.append((activity.phase, activity.error))

    client = Client()
    result = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "创建仿真"}]),
        ToolRuntime(ToolRegistry([])),
        tool_context(),
        max_rounds=4,
        max_tool_calls=4,
        max_output_tokens=6_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="medium",
        observer=observe,
    )

    assert client.calls == 2
    assert result.stop_reason == "completed"
    assert result.content == "已拆成较小文件。"
    assert result.tool_calls_used == 1
    assert activities[0] == ("planned", "")
    assert activities[1][0] == "failed"
    assert "输出达到上限" in activities[1][1]


@pytest.mark.asyncio
async def test_two_consecutive_truncated_tool_calls_stop_the_loop():
    class Client:
        calls = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            return {
                "content": "创建文件。",
                "tool_calls": [
                    {
                        "id": f"truncated-{self.calls}",
                        "function": {
                            "name": "edit_file",
                            "arguments": '{"path":"simulator.py","content":"unterminated',
                        },
                    }
                ],
            }, {"finish_reason": "length", "output_tokens": 16_000}

    async def observe(_activity):
        return None

    client = Client()
    result = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "创建仿真"}]),
        ToolRuntime(ToolRegistry([])),
        tool_context(),
        max_rounds=4,
        max_tool_calls=4,
        max_output_tokens=16_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert client.calls == 2
    assert result.stop_reason == "policy_stop"
    assert result.stop_detail == "repeated_truncated_tool_call"


@pytest.mark.asyncio
async def test_limit_rejects_a_text_encoded_tool_request_as_a_final_answer():
    class Client:
        @staticmethod
        async def tool_decision_with_usage(_messages, tools, **_kwargs):
            assert tools == []
            return {
                "content": '<tool_calls><invoke name="edit_file"></invoke></tool_calls>',
                "tool_calls": [],
            }, {"finish_reason": "stop"}

    async def observe(_activity):
        return None

    result = await run_tool_loop(
        Client(),
        ToolLoopState(
            [{"role": "user", "content": "完成项目"}],
            tool_calls_used=1,
        ),
        ToolRuntime(ToolRegistry([])),
        tool_context(),
        max_rounds=4,
        max_tool_calls=1,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert result.content == ""
    assert result.stop_reason == "budget_exhausted"
    assert result.stop_detail == "final_answer_requested_tool"


@pytest.mark.asyncio
async def test_required_first_tool_names_reject_an_unrelated_tool():
    class Registry:
        has_budget_exempt_tools = False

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
        max_tool_result_tokens=2_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    final_context = json.dumps(outcome.messages, ensure_ascii=False)
    assert all(f"result-{index}" in final_context for index in range(1, 5))


@pytest.mark.asyncio
async def test_chat_result_limit_does_not_divide_the_first_read_by_all_future_calls():
    async def read(_context, value):
        return ToolResult({"values": [value.query] * 80}, "读取完成")

    runtime = ToolRuntime(
        ToolRegistry(
            [
                ToolSpec(
                    "read",
                    "读取文件",
                    "读取数据",
                    RequiredKnowledgeInput,
                    read,
                    lambda _value: [],
                )
            ]
        )
    )

    class Client:
        calls = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return {
                    "content": "读取目标。",
                    "tool_calls": [
                        {
                            "id": "read-long",
                            "function": {
                                "name": "read",
                                "arguments": json.dumps({"query": "visible-marker"}),
                            },
                        }
                    ],
                }, {}
            return {"content": "完成", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "读取"}]),
        runtime,
        tool_context(),
        max_rounds=4,
        max_tool_calls=64,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        max_single_tool_result_tokens=80,
    )

    tool_message = next(item for item in result.messages if item["role"] == "tool")
    assert "visible-marker" in tool_message["content"]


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
        max_tool_result_tokens=500,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        max_calls_per_round=1,
    )

    assert executed == ["first"]
    assert result.tool_calls_used == 1
    assert result.active_tool_context_tokens > 0
    assert ("call-2", "planned", True) in activities
    assert ("call-2", "failed", False) in activities
    assistant_call = next(message for message in result.messages if message["role"] == "assistant")
    assert [call["id"] for call in assistant_call["tool_calls"]] == ["call-1"]


@pytest.mark.asyncio
async def test_one_model_round_executes_a_bounded_batch_serially_before_next_decision():
    executed = []

    async def read(_context, value):
        executed.append(value.query)
        return ToolResult({"query": value.query}, f"完成 {value.query}")

    runtime = ToolRuntime(
        ToolRegistry(
            [
                ToolSpec(
                    "read",
                    "读取",
                    "读取数据",
                    RequiredKnowledgeInput,
                    read,
                    lambda _value: [],
                )
            ]
        )
    )

    class Client:
        decisions = 0

        async def tool_decision_with_usage(self, messages, _tools, **_kwargs):
            self.decisions += 1
            assert not any(
                "本次运行还可执行" in str(message.get("content") or "") for message in messages
            )
            if self.decisions == 1:
                return {
                    "content": "本批依次读取两个目标。",
                    "tool_calls": [
                        {
                            "id": "first",
                            "function": {
                                "name": "read",
                                "arguments": json.dumps({"query": "A"}),
                            },
                        },
                        {
                            "id": "second",
                            "function": {
                                "name": "read",
                                "arguments": json.dumps({"query": "B"}),
                            },
                        },
                    ],
                }, {}
            tool_results = [message for message in messages if message["role"] == "tool"]
            assert [json.loads(message["content"])["query"] for message in tool_results] == [
                "A",
                "B",
            ]
            return {"content": "全部完成", "tool_calls": []}, {}

    activities = []
    narratives = []

    async def observe(activity):
        activities.append((activity.call_id, activity.phase))

    async def narrative(text):
        narratives.append(text)

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "批量读取"}]),
        runtime,
        tool_context(),
        max_rounds=2,
        max_tool_calls=4,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        narrative=narrative,
        max_calls_per_round=2,
    )

    assert result.content == "全部完成"
    assert executed == ["A", "B"]
    assert narratives == ["本批依次读取两个目标。"]
    assert activities == [
        ("first", "planned"),
        ("second", "planned"),
        ("first", "started"),
        ("first", "finished"),
        ("second", "started"),
        ("second", "finished"),
    ]


@pytest.mark.asyncio
async def test_tool_round_without_visible_model_content_emits_no_note():
    async def read(_context, value):
        return ToolResult({"query": value.query}, "读取完成")

    runtime = ToolRuntime(
        ToolRegistry(
            [
                ToolSpec(
                    "read",
                    "读取文件",
                    "读取数据",
                    RequiredKnowledgeInput,
                    read,
                    lambda _value: [],
                )
            ]
        )
    )

    class Client:
        calls = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "read-a",
                            "function": {
                                "name": "read",
                                "arguments": json.dumps({"query": "A"}),
                            },
                        },
                        {
                            "id": "read-b",
                            "function": {
                                "name": "read",
                                "arguments": json.dumps({"query": "B"}),
                            },
                        },
                    ],
                }, {}
            return {"content": "完成", "tool_calls": []}, {}

    narratives = []

    async def observe(_activity):
        return None

    async def narrative(text):
        narratives.append(text)

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "读取"}]),
        runtime,
        tool_context(),
        max_rounds=2,
        max_tool_calls=2,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        narrative=narrative,
    )

    assert result.content == "完成"
    assert narratives == []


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
        decisions = 0
        final_messages = []

        async def tool_decision_with_usage(self, messages, tools, **_kwargs):
            self.decisions += 1
            if self.decisions == 2:
                self.final_messages = messages
                assert tools == []
                return {
                    "content": "基于已有证据作答 [E1]。",
                    "tool_calls": [],
                }, {"input_tokens": 8, "output_tokens": 4}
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
    assert result.stop_reason == "completed"
    assert result.content == "基于已有证据作答 [E1]。"
    assert result.model_calls == 2
    assert activities == ["planned", "started", "finished"]
    assert "E1" in json.dumps(client.final_messages, ensure_ascii=False)
    assert client.final_messages[-1]["role"] == "system"
    assert "工具阶段已结束" in client.final_messages[-1]["content"]


@pytest.mark.asyncio
async def test_round_limit_allows_one_tool_free_final_answer():
    invoked = 0

    async def read(_context, _value):
        nonlocal invoked
        invoked += 1
        return ToolResult({"value": "done"}, "读取完成")

    class EmptyInput(BaseModel):
        pass

    registry = ToolRegistry([ToolSpec("read", "读取", "读取", EmptyInput, read, lambda _value: [])])

    class Client:
        decisions = 0

        async def tool_decision_with_usage(self, messages, tools, **_kwargs):
            self.decisions += 1
            if self.decisions == 1:
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "read-1",
                            "function": {"name": "read", "arguments": "{}"},
                        }
                    ],
                }, {}
            assert tools == []
            assert "工具阶段已结束" in messages[-1]["content"]
            return {"content": "最终回答", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "读取后回答"}]),
        ToolRuntime(registry),
        tool_context(),
        max_rounds=1,
        max_tool_calls=2,
        max_output_tokens=1000,
        max_tool_result_tokens=1000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert invoked == 1
    assert result.stop_reason == "completed"
    assert result.content == "最终回答"
