import json

import pytest
from pydantic import BaseModel

from app.runtime.tool_contracts import (
    ToolContext,
    ToolRegistry,
    ToolResult,
    ToolSpec,
)
from app.runtime.tool_call_planning import ToolCallPlan, assistant_tool_message
from app.runtime.tool_loop import run_tool_loop
from app.runtime.tool_runtime import ToolRuntime
from app.runtime.tool_state import ToolLoopState


class EmptyInput(BaseModel):
    pass


async def _unused(_context, _value):
    return ToolResult({}, "unused")


class RejectGuard:
    def evaluate(self, *_args, **_kwargs):
        raise AssertionError("无效工具请求不应进入权限或重复执行审批")


@pytest.mark.asyncio
async def test_repeated_malformed_tool_request_stops_without_approval():
    class Client:
        calls = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": f"bad-{self.calls}",
                        "type": "function",
                        "function": {"name": "apply_patch", "arguments": "{"},
                    }
                ],
            }, {}

    registry = ToolRegistry(
        [
            ToolSpec(
                "apply_patch",
                "应用补丁",
                "test",
                EmptyInput,
                _unused,
                lambda _value: [],
            )
        ]
    )
    activities = []

    async def observe(activity):
        activities.append(activity)

    client = Client()
    result = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "修改文件"}]),
        ToolRuntime(registry, call_guard=RejectGuard()),
        ToolContext("invalid-request-test"),
        max_rounds=6,
        max_tool_calls=6,
        max_output_tokens=1000,
        max_tool_result_tokens=2000,
        max_context_tokens=10_000,
        thinking_effort="off",
        observer=observe,
    )

    assert result.stop_reason == "policy_stop"
    assert result.stop_detail == "repeated_invalid_tool_call"
    assert result.tool_calls_used == 2
    assert client.calls == 2
    assert [activity.phase for activity in activities] == [
        "planned",
        "failed",
        "planned",
        "failed",
    ]
    failures = [
        json.loads(message["content"])
        for message in result.messages
        if message["role"] == "tool"
    ]
    assert all("当前工具 schema" in failure["reason"] for failure in failures)


def test_unknown_tool_error_lists_the_actual_registry():
    registry = ToolRegistry(
        [
            ToolSpec(
                "read_file",
                "读取文件",
                "test",
                EmptyInput,
                _unused,
                lambda _value: [],
            )
        ]
    )

    with pytest.raises(ValueError, match="可用工具：read_file"):
        registry.get("invented_tool")


def test_large_tool_arguments_are_hashed_in_followup_context():
    arguments = json.dumps({"new_text": "x" * 20_000})
    raw = {
        "id": "large-call",
        "type": "function",
        "function": {"name": "apply_patch", "arguments": arguments},
    }
    plan = ToolCallPlan(raw, "large-call", "apply_patch", {}, "invalid", None, None, False)

    message = assistant_tool_message({"content": "", "tool_calls": [raw]}, [plan])
    projected = json.loads(message["tool_calls"][0]["function"]["arguments"])

    assert projected["context_projection"] == "validated arguments omitted"
    assert projected["original_chars"] == len(arguments)
    assert len(projected["sha256"]) == 64
    assert "x" * 100 not in json.dumps(message)
