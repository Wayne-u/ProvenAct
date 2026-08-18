import asyncio
import json

import pytest
from pydantic import BaseModel, Field

import app.runtime.tools.round_execution as tool_execution_module
from app.core.config import get_settings
from app.runtime.tools.artifacts import render_tool_payload
from app.runtime.tools.audit import tool_execution_id
from app.runtime.tools.context import ToolContextBuffer
from app.runtime.tools.contracts import (
    DisplayField,
    InvokedTool,
    ToolContext,
    ToolRegistry,
    ToolResult,
    ToolSpec,
)
from app.runtime.tools.loop import run_tool_loop
from app.runtime.tools.model_stream import _without_final_answer_end_marker, request_tool_decision
from app.runtime.tools.execution_profile import (
    serial_profile,
    workspace_read_profile,
    workspace_write_profile,
)
from app.runtime.tools.prompt_lineage import record_prompt_request
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import (
    FINAL_ANSWER_STREAM_MARKER,
    AssistantStreamUpdate,
    BoundaryUpdate,
    ToolLoopState,
)
from tests.tool_runtime_support import FakeRuntime, fake_spec, tool_context


def test_tool_context_only_carries_orchestration_state():
    assert set(ToolContext.__dataclass_fields__) == {
        "run_id",
        "call_id",
        "progress_sink",
        "preflight",
        "resource_versions",
        "visible_context_keys",
        "agent_mode",
    }


def test_tool_context_rejects_non_executable_historical_receipt():
    buffer = ToolContextBuffer(
        [{"role": "user", "content": "继续任务"}],
        max_context_tokens=10_000,
        max_tool_tokens=5_000,
    )
    receipt = {
        "role": "assistant",
        "content": json.dumps(
            {
                "context_record": "historical_tool_receipts",
                "reuse_as_tool_arguments": False,
                "calls": [],
            }
        ),
    }

    with pytest.raises(ValueError, match="缺少对应结果"):
        buffer.add_group(receipt, [], context_keys=set(), kind="text")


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
async def test_tool_loop_projects_model_snapshots_and_final_disposition():
    class Client:
        async def tool_decision_with_usage(self, *_args, **kwargs):
            observe = kwargs["on_text_snapshot"]
            await observe("<provenact-final")
            await observe(f"{FINAL_ANSWER_STREAM_MARKER}正在")
            await observe(f"{FINAL_ANSWER_STREAM_MARKER}正在回答")
            await observe(f"{FINAL_ANSWER_STREAM_MARKER}正在回答\n\n</provenact-final-")
            return {
                "content": (f"{FINAL_ANSWER_STREAM_MARKER}正在回答\n\n</provenact-final-answer>"),
                "tool_calls": [],
            }, {"finish_reason": "stop"}

    updates = []

    async def observe_stream(update: AssistantStreamUpdate):
        updates.append(update)

    async def observe_tool(_activity):
        return None

    outcome = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "回答"}]),
        ToolRuntime(ToolRegistry([])),
        tool_context(),
        max_rounds=1,
        max_tool_calls=1,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=10_000,
        thinking_effort="off",
        observer=observe_tool,
        assistant_stream=observe_stream,
    )

    assert outcome.content == "正在回答"
    assert updates == [
        AssistantStreamUpdate("started"),
        AssistantStreamUpdate("delta", "正在", "answer"),
        AssistantStreamUpdate("delta", "正在回答", "answer"),
        AssistantStreamUpdate("delta", "正在回答", "answer"),
        AssistantStreamUpdate("finished", "正在回答", "answer"),
    ]


@pytest.mark.asyncio
async def test_tool_decision_routes_unmarked_snapshots_as_progress():
    class Client:
        async def tool_decision_with_usage(self, *_args, **kwargs):
            await kwargs["on_text_snapshot"]("正在检查工作区")
            return {"content": "正在检查工作区", "tool_calls": []}, {"finish_reason": "stop"}

    updates = []

    async def observe(update: AssistantStreamUpdate):
        updates.append(update)

    decision, _usage = await request_tool_decision(
        Client(),
        [{"role": "user", "content": "检查"}],
        [],
        thinking_effort="off",
        tool_choice="auto",
        max_tokens=100,
        observer=observe,
    )

    assert decision["content"] == "正在检查工作区"
    assert decision["_content_route"] == "progress"
    assert updates == [
        AssistantStreamUpdate("started"),
        AssistantStreamUpdate("delta", "正在检查工作区", "streaming"),
    ]


@pytest.mark.asyncio
async def test_tool_loop_records_unmarked_progress_before_continuing():
    class Registry:
        has_budget_exempt_tools = False

        @staticmethod
        def definitions(**_kwargs):
            return [{"type": "function", "function": {"name": "work"}}]

        @staticmethod
        def get(_name):
            return fake_spec()

    class Invoker:
        registry = Registry()

        @staticmethod
        async def invoke_many(_session_factory, _context, _calls):
            return [InvokedTool("work", "执行工作", [], ToolResult({}, "完成一步"))]

    class Client:
        choices = []
        prompts = []

        async def tool_decision_with_usage(self, messages, *_args, **kwargs):
            self.choices.append(kwargs["tool_choice"])
            self.prompts.append(messages)
            if len(self.choices) == 1:
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-work",
                            "function": {"name": "work", "arguments": "{}"},
                        }
                    ],
                }, {"finish_reason": "tool_calls"}
            if len(self.choices) == 2:
                await kwargs["on_text_snapshot"]("工作已经完成，现在汇总")
                return {"content": "工作已经完成，现在汇总", "tool_calls": []}, {
                    "finish_reason": "stop"
                }
            return {
                "content": f"{FINAL_ANSWER_STREAM_MARKER}任务完成",
                "tool_calls": [],
            }, {"finish_reason": "stop"}

    updates = []

    async def observe_stream(update: AssistantStreamUpdate):
        updates.append(update)

    async def observe_tool(_activity):
        return None

    client = Client()
    outcome = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "完成任务"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=4,
        max_tool_calls=2,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=10_000,
        thinking_effort="off",
        observer=observe_tool,
        assistant_stream=observe_stream,
    )

    assert outcome.content == "任务完成"
    assert outcome.tool_calls_used == 1
    assert client.choices == ["auto", "auto", "auto"]
    assert "工作已经完成，现在汇总" in client.prompts[2][-1]["content"]
    assert "runtime_progress_continuation" in client.prompts[2][-1]["content"]
    assert AssistantStreamUpdate("finished", "工作已经完成，现在汇总", "continued") in updates


def test_final_answer_marker_parser_preserves_a_literal_trailing_less_than_sign():
    assert _without_final_answer_end_marker("最终比例 3 <") == "最终比例 3 <"
    assert _without_final_answer_end_marker("<") == "<"


@pytest.mark.asyncio
async def test_unmarked_guidance_progress_is_not_forced_into_a_final_answer():
    class Client:
        calls = 0

        async def tool_decision_with_usage(self, messages, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return {"content": "我先检查一下当前状态", "tool_calls": []}, {
                    "finish_reason": "stop"
                }
            assert "runtime_progress_continuation" in messages[-1]["content"]
            return {
                "content": f"{FINAL_ANSWER_STREAM_MARKER}已按引导完成",
                "tool_calls": [],
            }, {"finish_reason": "stop"}

    state = ToolLoopState([{"role": "user", "content": "调整任务"}])
    state.guidance_response_pending = True

    async def observe_tool(_activity):
        return None

    client = Client()
    outcome = await run_tool_loop(
        client,
        state,
        ToolRuntime(ToolRegistry([])),
        tool_context(),
        max_rounds=3,
        max_tool_calls=1,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=10_000,
        thinking_effort="off",
        observer=observe_tool,
    )

    assert outcome.content == "已按引导完成"
    assert client.calls == 2
    assert state.guidance_response_pending is False


@pytest.mark.asyncio
async def test_repeated_unmarked_progress_fails_without_spinning_to_the_round_limit():
    class Client:
        calls = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            return {"content": "仍在处理", "tool_calls": []}, {"finish_reason": "stop"}

    async def observe_tool(_activity):
        return None

    client = Client()
    with pytest.raises(RuntimeError, match="连续返回未标记的过程说明"):
        await run_tool_loop(
            client,
            ToolLoopState([{"role": "user", "content": "继续"}]),
            ToolRuntime(ToolRegistry([])),
            tool_context(),
            max_rounds=100,
            max_tool_calls=1,
            max_output_tokens=1_000,
            max_tool_result_tokens=1_000,
            max_context_tokens=10_000,
            thinking_effort="off",
            observer=observe_tool,
        )

    assert client.calls == 3


@pytest.mark.asyncio
async def test_tool_loop_returns_empty_response_for_run_level_task_parking():
    class Client:
        async def tool_decision_with_usage(self, *_args, **_kwargs):
            return {"content": "", "tool_calls": []}, {"finish_reason": "stop"}

    async def observe_tool(_activity):
        return None

    outcome = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "等待后台任务"}]),
        ToolRuntime(ToolRegistry([])),
        tool_context(),
        max_rounds=1,
        max_tool_calls=1,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=10_000,
        thinking_effort="off",
        observer=observe_tool,
    )

    assert outcome.stop_reason == "empty_response"


@pytest.mark.asyncio
async def test_boundary_input_supersedes_an_uncommitted_model_answer():
    class Client:
        calls = 0
        prompts = []

        async def tool_decision_with_usage(self, messages, _tools, **_kwargs):
            self.calls += 1
            self.prompts.append(messages)
            content = (
                f"{FINAL_ANSWER_STREAM_MARKER}旧回答"
                if self.calls == 1
                else f"{FINAL_ANSWER_STREAM_MARKER}按新消息回答"
            )
            return {"content": content, "tool_calls": []}, {"finish_reason": "stop"}

    boundary_calls = 0

    async def boundary(_state):
        nonlocal boundary_calls
        boundary_calls += 1
        if boundary_calls == 2:
            return BoundaryUpdate([{"role": "user", "content": "任务已经完成"}])
        return BoundaryUpdate([])

    async def observe_tool(_activity):
        return None

    client = Client()
    outcome = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "等待任务"}]),
        ToolRuntime(ToolRegistry([])),
        tool_context(),
        max_rounds=2,
        max_tool_calls=1,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=10_000,
        thinking_effort="off",
        observer=observe_tool,
        boundary_input=boundary,
    )

    assert outcome.content == "按新消息回答"
    assert client.calls == 2
    assert client.prompts[1][-1]["content"] == "任务已经完成"


@pytest.mark.asyncio
async def test_tool_loop_closes_partial_stream_when_canceled():
    class Client:
        async def tool_decision_with_usage(self, *_args, **kwargs):
            await kwargs["on_text_snapshot"]("部分回答")
            raise asyncio.CancelledError

    updates = []

    async def observe_stream(update: AssistantStreamUpdate):
        updates.append(update)

    async def observe_tool(_activity):
        return None

    with pytest.raises(asyncio.CancelledError):
        await run_tool_loop(
            Client(),
            ToolLoopState([{"role": "user", "content": "回答"}]),
            ToolRuntime(ToolRegistry([])),
            tool_context(),
            max_rounds=1,
            max_tool_calls=1,
            max_output_tokens=1_000,
            max_tool_result_tokens=1_000,
            max_context_tokens=10_000,
            thinking_effort="off",
            observer=observe_tool,
            assistant_stream=observe_stream,
        )

    assert updates[-1] == AssistantStreamUpdate("finished", disposition="canceled")


@pytest.mark.asyncio
async def test_artifact_result_exposes_its_real_execution_id_to_the_model():
    class EmptyInput(BaseModel):
        pass

    async def read(_context, _value):
        return ToolResult(
            {"path": "large.txt"},
            "大型结果已保存",
            context_key="read-receipt",
            context_key_requires_inline=True,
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
            return {"content": f"{FINAL_ANSWER_STREAM_MARKER}完成", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    client = Client()
    outcome = await run_tool_loop(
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
    assert payload["continuation"] == {
        "tool": "read_tool_output",
        "arguments": {
            "execution_id": payload["execution_id"],
            "offset": 0,
            "max_chars": get_settings().agent_tool_output_page_chars,
        },
    }
    assert all(
        "read-receipt" not in group.get("context_keys", []) for group in outcome.state.groups
    )


@pytest.mark.asyncio
async def test_tool_result_can_add_visual_content_to_the_next_model_call():
    class EmptyInput(BaseModel):
        pass

    visual_content = [
        {"type": "text", "text": "查看图片"},
        {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,aW1hZ2U="},
        },
    ]

    async def view(_context, _value):
        return ToolResult(
            {"path": "screen.png"},
            "已查看图片",
            model_content=visual_content,
        )

    runtime = ToolRuntime(
        ToolRegistry(
            [ToolSpec("view_image", "查看图片", "查看", EmptyInput, view, lambda _value: [])]
        )
    )

    class Client:
        calls = 0
        final_messages = []

        async def tool_decision_with_usage(self, messages, _tools, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return {
                    "tool_calls": [
                        {
                            "id": "image-call",
                            "function": {"name": "view_image", "arguments": "{}"},
                        }
                    ],
                }, {}
            self.final_messages = messages
            return {"content": f"{FINAL_ANSWER_STREAM_MARKER}完成", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    client = Client()
    outcome = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "检查截图"}]),
        runtime,
        tool_context(),
        max_rounds=2,
        max_tool_calls=2,
        max_output_tokens=1_000,
        max_tool_result_tokens=10_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert client.final_messages[-1] == {
        "role": "user",
        "content": visual_content,
    }
    assert outcome.state.groups[0]["internal_messages"] == [client.final_messages[-1]]


@pytest.mark.asyncio
async def test_repeated_read_executes_again_and_consumes_budget():
    class ReadInput(BaseModel):
        path: str

    reads = 0

    async def read(_context, value):
        nonlocal reads
        reads += 1
        return ToolResult(
            {"path": value.path, "content": f"version-{reads}"},
            "读取完成",
        )

    runtime = ToolRuntime(
        ToolRegistry(
            [
                ToolSpec(
                    "read_file",
                    "读取文件",
                    "读取",
                    ReadInput,
                    read,
                    lambda value: [DisplayField("路径", value.path)],
                )
            ]
        )
    )

    class Client:
        calls = 0
        final_messages = []

        async def tool_decision_with_usage(self, messages, _tools, **_kwargs):
            self.calls += 1
            if self.calls <= 2:
                return {
                    "tool_calls": [
                        {
                            "id": f"read-{self.calls}",
                            "function": {
                                "name": "read_file",
                                "arguments": '{"path":"brief.txt"}',
                            },
                        }
                    ],
                }, {}
            self.final_messages = messages
            return {"content": f"{FINAL_ANSWER_STREAM_MARKER}完成", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    client = Client()
    result = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "读取最新内容"}]),
        runtime,
        tool_context(),
        max_rounds=3,
        max_tool_calls=3,
        max_output_tokens=1_000,
        max_tool_result_tokens=10_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    payloads = [
        json.loads(message["content"])
        for message in client.final_messages
        if message["role"] == "tool"
    ]
    assert [payload["content"] for payload in payloads] == [
        "version-1",
        "version-2",
    ]
    assert reads == 2
    assert result.tool_calls_used == 2


@pytest.mark.asyncio
async def test_truncated_final_answer_continues_without_thinking():
    class Client:
        efforts = []
        prompts = []

        async def tool_decision_with_usage(self, messages, *_args, **kwargs):
            self.efforts.append(kwargs["thinking_effort"])
            self.prompts.append(messages)
            if len(self.efforts) == 1:
                return {
                    "content": f"{FINAL_ANSWER_STREAM_MARKER}前半段",
                    "tool_calls": [],
                }, {"finish_reason": "length", "output_tokens": 10_000}
            return {
                "content": f"{FINAL_ANSWER_STREAM_MARKER}后半段",
                "tool_calls": [],
            }, {"finish_reason": "stop", "output_tokens": 10}

    async def observe(_activity):
        return None

    client = Client()
    result = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "回答问题"}]),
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

    assert result.stop_reason == "completed"
    assert result.content == "前半段后半段"
    assert client.efforts == ["high", "off"]
    assert "runtime_output_limit_continuation" in client.prompts[1][-1]["content"]
    assert "前半段" in client.prompts[1][-1]["content"]


@pytest.mark.asyncio
async def test_reasoning_limit_keeps_required_tool_choice_for_action_retry():
    class Registry:
        has_budget_exempt_tools = False

        @staticmethod
        def definitions(**_kwargs):
            return [{"type": "function", "function": {"name": "work"}}]

        @staticmethod
        def get(_name):
            return fake_spec()

    class Invoker:
        registry = Registry()

        @staticmethod
        async def invoke_many(_session_factory, _context, _calls):
            return [InvokedTool("work", "执行工作", [], ToolResult({}, "完成一步"))]

    class Client:
        choices = []
        efforts = []

        async def tool_decision_with_usage(self, *_args, **kwargs):
            self.choices.append(kwargs["tool_choice"])
            self.efforts.append(kwargs["thinking_effort"])
            if len(self.choices) == 1:
                return {"content": "", "tool_calls": []}, {
                    "finish_reason": "length",
                    "output_tokens": 10_000,
                    "reasoning_tokens": 10_000,
                }
            if len(self.choices) == 2:
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-work",
                            "function": {"name": "work", "arguments": "{}"},
                        }
                    ],
                }, {"finish_reason": "tool_calls"}
            return {
                "content": f"{FINAL_ANSWER_STREAM_MARKER}任务完成",
                "tool_calls": [],
            }, {"finish_reason": "stop"}

    async def observe(_activity):
        return None

    client = Client()
    result = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "执行任务"}]),
        FakeRuntime(Invoker()),
        tool_context(),
        max_rounds=2,
        max_tool_calls=2,
        max_output_tokens=10_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="max",
        tool_policy="required",
        observer=observe,
    )

    assert result.stop_reason == "completed"
    assert result.tool_calls_used == 1
    assert client.choices == ["required", "required", "auto"]
    assert client.efforts == ["max", "off", "max"]


@pytest.mark.asyncio
async def test_repeated_reasoning_limits_return_auditable_incomplete_outcome():
    class Client:
        efforts = []

        async def tool_decision_with_usage(self, *_args, **kwargs):
            self.efforts.append(kwargs["thinking_effort"])
            return {"content": "", "tool_calls": []}, {
                "finish_reason": "length",
                "output_tokens": 10_000,
                "reasoning_tokens": 10_000,
            }

    async def observe(_activity):
        return None

    client = Client()
    result = await run_tool_loop(
        client,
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

    assert result.finish_reason == "length"
    assert result.stop_reason == "output_exhausted"
    assert result.stop_detail == (
        "reasoning_only:recoveries=3:output_tokens=10000:reasoning_tokens=10000"
    )
    assert client.efforts == ["high", "off", "off", "off"]


@pytest.mark.asyncio
async def test_truncated_tool_json_gets_one_smaller_retry():
    class Client:
        calls = 0
        efforts = []
        requests = []

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            self.efforts.append(_kwargs["thinking_effort"])
            self.requests.append(_args[0])
            if self.calls == 2:
                return {
                    "content": f"{FINAL_ANSWER_STREAM_MARKER}已拆成较小文件。",
                    "tool_calls": [],
                }, {"finish_reason": "stop"}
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
    assert result.tool_calls_used == 0
    assert client.efforts == ["medium", "medium"]
    assert activities == []
    assert any(
        "runtime_output_limit_continuation" in message.get("content", "")
        for message in client.requests[1]
    )


@pytest.mark.asyncio
async def test_repeated_truncated_tool_calls_exhaust_recovery_budget():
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

    assert client.calls == 4
    assert result.stop_reason == "output_exhausted"
    assert result.tool_calls_used == 0
    assert result.stop_detail == (
        "truncated_tool_call:recoveries=3:output_tokens=16000:reasoning_tokens=0"
    )


@pytest.mark.asyncio
async def test_limit_exits_before_requesting_an_in_loop_final_answer():
    class Client:
        @staticmethod
        async def tool_decision_with_usage(*_args, **_kwargs):
            raise AssertionError("工具上限后的答复必须由隔离收尾调用生成")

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
    assert result.stop_detail == ""


@pytest.mark.asyncio
async def test_required_first_tool_names_reject_an_unrelated_tool():
    class Registry:
        has_budget_exempt_tools = False

        @staticmethod
        def definitions(**_kwargs):
            return [{"type": "function", "function": {"name": "find_files"}}]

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
                            "name": "find_files",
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
                "find_files",
                "查找文件",
                "",
                RequiredKnowledgeInput,
                _unused_tool,
                lambda _value: [],
            ),
        ]
    )


@pytest.mark.asyncio
async def test_required_first_tool_rejects_invalid_parameters_with_stable_schema():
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

    assert offered_names == ["find_files", "search_knowledge"]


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
                            "name": "find_files",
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
    assert any(item.phase == "failed" and item.tool_name == "find_files" for item in activities)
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
            return {"content": f"{FINAL_ANSWER_STREAM_MARKER}完成", "tool_calls": []}, {}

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
async def test_context_epoch_uses_expanded_buffer_for_new_tool_result(monkeypatch):
    budgets = []
    original_project = tool_execution_module.project_tool_result

    def capture_budget(*args, **kwargs):
        budgets.append(kwargs["max_tokens"])
        return original_project(*args, **kwargs)

    monkeypatch.setattr(tool_execution_module, "project_tool_result", capture_budget)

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
                    "content": "读取目标。",
                    "tool_calls": [
                        {
                            "id": "epoch-read",
                            "function": {
                                "name": "read",
                                "arguments": json.dumps({"query": "marker"}),
                            },
                        }
                    ],
                }, {}
            return {"content": f"{FINAL_ANSWER_STREAM_MARKER}完成", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    await run_tool_loop(
        Client(),
        ToolLoopState(
            [{"role": "user", "content": "继续"}],
            context_epoch=1,
        ),
        runtime,
        tool_context(),
        max_rounds=2,
        max_tool_calls=1,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert budgets and budgets[0] > 1_000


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
async def test_one_model_round_executes_parallel_batch_in_original_result_order(
    monkeypatch,
):
    executed = []
    completed = []
    active = 0
    max_active = 0
    result_budgets = []
    original_project = tool_execution_module.project_tool_result

    def capture_result_budget(*args, **kwargs):
        result_budgets.append(kwargs["max_tokens"])
        return original_project(*args, **kwargs)

    monkeypatch.setattr(
        tool_execution_module,
        "project_tool_result",
        capture_result_budget,
    )

    async def read(_context, value):
        nonlocal active, max_active
        executed.append(value.query)
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.04 if value.query == "A" else 0.01)
        completed.append(value.query)
        active -= 1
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
            assert [json.loads(message["content"])["summary"] for message in tool_results] == [
                "完成 A",
                "完成 B",
            ]
            return {
                "content": f"{FINAL_ANSWER_STREAM_MARKER}全部完成",
                "tool_calls": [],
            }, {}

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
        max_tool_result_tokens=300,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        narrative=narrative,
        max_calls_per_round=2,
        max_parallel_tools=2,
        max_single_tool_result_tokens=250,
    )

    assert result.content == "全部完成"
    assert executed == ["A", "B"]
    assert completed == ["B", "A"]
    assert max_active == 2
    assert result_budgets[0] < result_budgets[1]
    assert narratives == ["本批依次读取两个目标。"]
    assert activities == [
        ("first", "planned"),
        ("second", "planned"),
        ("first", "started"),
        ("second", "started"),
        ("first", "finished"),
        ("second", "finished"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("barrier_kind", ["run", "workspace"])
async def test_non_parallel_tool_is_a_barrier_between_parallel_batches(
    tmp_path,
    barrier_kind,
):
    events = []
    active = 0

    async def parallel(_context, value):
        nonlocal active
        active += 1
        events.append(f"start-{value.query}")
        await asyncio.sleep(0.01)
        events.append(f"end-{value.query}")
        active -= 1
        return ToolResult({"query": value.query}, value.query)

    async def barrier(_context, value):
        assert active == 0
        events.append(f"start-{value.query}")
        await asyncio.sleep(0)
        events.append(f"end-{value.query}")
        return ToolResult({"query": value.query}, value.query)

    runtime = ToolRuntime(
        ToolRegistry(
            [
                ToolSpec(
                    "parallel",
                    "并行",
                    "",
                    RequiredKnowledgeInput,
                    parallel,
                    lambda _value: [],
                    execution=workspace_read_profile(tmp_path),
                ),
                ToolSpec(
                    "barrier",
                    "屏障",
                    "",
                    RequiredKnowledgeInput,
                    barrier,
                    lambda _value: [],
                    execution=(
                        workspace_write_profile(tmp_path)
                        if barrier_kind == "workspace"
                        else serial_profile()
                    ),
                ),
            ]
        )
    )

    class Client:
        calls = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls > 1:
                return {
                    "content": f"{FINAL_ANSWER_STREAM_MARKER}完成",
                    "tool_calls": [],
                }, {}
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": name,
                        "function": {
                            "name": tool,
                            "arguments": json.dumps({"query": name}),
                        },
                    }
                    for name, tool in (
                        ("first", "parallel"),
                        ("middle", "barrier"),
                        ("last", "parallel"),
                    )
                ],
            }, {}

    async def observe(_activity):
        return None

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "执行"}]),
        runtime,
        tool_context(),
        max_rounds=2,
        max_tool_calls=4,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert result.content == "完成"
    assert events == [
        "start-first",
        "end-first",
        "start-middle",
        "end-middle",
        "start-last",
        "end-last",
    ]


@pytest.mark.asyncio
async def test_exclusive_skill_executes_and_defers_mixed_siblings():
    executed = []

    async def invoke(_context, value):
        executed.append(value.query)
        return ToolResult({"query": value.query}, f"完成 {value.query}")

    runtime = ToolRuntime(
        ToolRegistry(
            [
                ToolSpec(
                    "invoke_skill",
                    "Skill",
                    "",
                    RequiredKnowledgeInput,
                    invoke,
                    lambda _value: [],
                    budget_cost=0,
                    exclusive_round=True,
                ),
                ToolSpec(
                    "read_file",
                    "读取文件",
                    "",
                    RequiredKnowledgeInput,
                    invoke,
                    lambda _value: [],
                ),
            ]
        )
    )

    class Client:
        calls = 0

        async def tool_decision_with_usage(self, messages, _tools, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return {
                    "tool_calls": [
                        {
                            "id": "skill",
                            "function": {
                                "name": "invoke_skill",
                                "arguments": '{"query":"office"}',
                            },
                        },
                        {
                            "id": "read",
                            "function": {
                                "name": "read_file",
                                "arguments": '{"query":"report.docx"}',
                            },
                        },
                    ]
                }, {}
            results = [json.loads(item["content"]) for item in messages if item["role"] == "tool"]
            assert results[1]["status"] == "deferred"
            return {
                "content": f"{FINAL_ANSWER_STREAM_MARKER}已按 Skill 上下文重新规划",
                "tool_calls": [],
            }, {}

    activities = []

    async def observe(activity):
        activities.append((activity.call_id, activity.phase))

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "处理报告"}]),
        runtime,
        tool_context(),
        max_rounds=2,
        max_tool_calls=2,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert result.content == "已按 Skill 上下文重新规划"
    assert executed == ["office"]
    assert ("read", "deferred") in activities
    assert not any(call_id == "read" and phase == "failed" for call_id, phase in activities)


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
            return {"content": f"{FINAL_ANSWER_STREAM_MARKER}完成", "tool_calls": []}, {}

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
        max_tool_calls=3,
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
async def test_tool_limit_preserves_evidence_for_isolated_finalization():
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

        async def tool_decision_with_usage(self, _messages, _tools, **_kwargs):
            self.decisions += 1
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
    assert result.stop_reason == "budget_exhausted"
    assert result.content == ""
    assert result.model_calls == 1
    assert activities == ["planned", "started", "finished"]
    assert result.citations[0]["evidence_id"] == "E1"


@pytest.mark.asyncio
async def test_round_limit_exits_for_isolated_finalization():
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

        async def tool_decision_with_usage(self, _messages, _tools, **_kwargs):
            self.decisions += 1
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "read-1",
                        "function": {"name": "read", "arguments": "{}"},
                    }
                ],
            }, {}

    async def observe(_activity):
        return None

    client = Client()
    result = await run_tool_loop(
        client,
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
    assert result.stop_reason == "round_limit"
    assert result.content == ""
    assert client.decisions == 1


def test_prompt_lineage_requires_append_only_messages_and_stable_schema():
    state = ToolLoopState([{"role": "user", "content": "开始"}])
    definitions = [{"type": "function", "function": {"name": "read"}}]
    first = [{"role": "user", "content": "开始"}]
    second = [*first, {"role": "assistant", "content": "继续"}]

    record_prompt_request(state, first, definitions)
    record_prompt_request(state, second, definitions)

    with pytest.raises(RuntimeError, match="消息前缀被改写"):
        record_prompt_request(
            state,
            [{"role": "user", "content": "被改写"}, second[-1]],
            definitions,
        )
    with pytest.raises(RuntimeError, match="工具 Schema 发生变化"):
        record_prompt_request(
            state,
            second,
            [{"type": "function", "function": {"name": "write"}}],
        )
