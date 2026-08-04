import json

import pytest
from pydantic import BaseModel

from app.runtime.tools.contracts import (
    ToolContext,
    ToolRegistry,
    ToolResult,
    ToolSpec,
)
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.failures import render_failure_payload
from app.runtime.tools.planning import ToolCallPlan, assistant_tool_message
from app.runtime.tools.loop import run_tool_loop
from app.runtime.tools.policy import PolicyEvaluation
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import FINAL_ANSWER_STREAM_MARKER, ToolLoopState


class EmptyInput(BaseModel):
    pass


class PairInput(BaseModel):
    first: str
    second: str


async def _unused(_context, _value):
    return ToolResult({}, "unused")


def test_tool_failure_payload_preserves_retry_semantics():
    denied = json.loads(
        render_failure_payload(
            ToolFailure(
                "当前策略拒绝执行",
                code="POLICY_DENIED",
                retryable=False,
                details={"rule": "workspace"},
            )
        )
    )

    assert denied == {
        "status": "denied",
        "error": {
            "code": "POLICY_DENIED",
            "message": "当前策略拒绝执行",
            "retryable": False,
            "details": {"rule": "workspace"},
        },
    }


class RejectGuard:
    def evaluate(self, *_args, **_kwargs):
        raise AssertionError("无效工具请求不应进入权限或重复执行审批")


@pytest.mark.asyncio
async def test_typed_guard_denial_reaches_model_failure_payload():
    class Client:
        calls = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 2:
                return {
                    "content": f"{FINAL_ANSWER_STREAM_MARKER}已停止无关调用。",
                    "tool_calls": [],
                }, {}
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "off-goal",
                        "type": "function",
                        "function": {"name": "probe", "arguments": "{}"},
                    }
                ],
            }, {}

    class Guard:
        def evaluate(self, *_args, **_kwargs):
            return PolicyEvaluation(
                "deny",
                "占位调用不推进用户目标",
                failure_code="OFF_GOAL_ACTION",
            )

    async def observe(_activity):
        return None

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "修复真实问题"}]),
        ToolRuntime(
            ToolRegistry(
                [ToolSpec("probe", "Probe", "", EmptyInput, _unused, lambda _value: [])]
            ),
            call_guard=Guard(),
        ),
        ToolContext("typed-guard-test"),
        max_rounds=3,
        max_tool_calls=3,
        max_output_tokens=1000,
        max_tool_result_tokens=2000,
        max_context_tokens=10_000,
        thinking_effort="off",
        observer=observe,
    )

    failures = [
        json.loads(message["content"])
        for message in result.messages
        if message["role"] == "tool"
    ]
    assert failures[0]["error"] == {
        "code": "OFF_GOAL_ACTION",
        "message": "占位调用不推进用户目标",
        "retryable": False,
        "details": {},
    }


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
                        "function": {"name": "edit_file", "arguments": "{"},
                    }
                ],
            }, {}

    registry = ToolRegistry(
        [
            ToolSpec(
                "edit_file",
                "编辑文件",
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
        json.loads(message["content"]) for message in result.messages if message["role"] == "tool"
    ]
    assert all(
        failure["error"]["code"] == "INVALID_ARGUMENT"
        and failure["error"]["retryable"] is True
        and "当前工具 schema" in failure["error"]["message"]
        for failure in failures
    )


@pytest.mark.asyncio
async def test_duplicate_invalid_calls_in_one_response_get_a_correction_round():
    class Client:
        calls = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 2:
                return {
                    "content": f"{FINAL_ANSWER_STREAM_MARKER}已根据错误反馈修正。",
                    "tool_calls": [],
                }, {}
            call = {
                "function": {"name": "edit_file", "arguments": "{"},
            }
            return {
                "content": "",
                "tool_calls": [
                    {"id": "bad-first", **call},
                    {"id": "bad-second", **call},
                ],
            }, {}

    registry = ToolRegistry(
        [ToolSpec("edit_file", "编辑文件", "test", EmptyInput, _unused, lambda _: [])]
    )

    async def observe(_activity):
        return None

    client = Client()
    result = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "修改文件"}]),
        ToolRuntime(registry),
        ToolContext("duplicate-invalid-test"),
        max_rounds=3,
        max_tool_calls=4,
        max_output_tokens=1000,
        max_tool_result_tokens=2000,
        max_context_tokens=10_000,
        thinking_effort="off",
        observer=observe,
    )

    assert result.stop_reason == "completed"
    assert result.tool_calls_used == 2
    assert client.calls == 2


@pytest.mark.asyncio
async def test_different_invalid_shapes_do_not_trigger_repeat_stop():
    class Client:
        calls = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 3:
                return {
                    "content": f"{FINAL_ANSWER_STREAM_MARKER}已停止错误调用",
                    "tool_calls": [],
                }, {}
            arguments = {"first": "x"} if self.calls == 1 else {"second": "x"}
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": f"bad-{self.calls}",
                        "function": {
                            "name": "pair",
                            "arguments": json.dumps(arguments),
                        },
                    }
                ],
            }, {}

    registry = ToolRegistry(
        [ToolSpec("pair", "Pair", "test", PairInput, _unused, lambda _value: [])]
    )

    async def observe(_activity):
        return None

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "测试错误签名"}]),
        ToolRuntime(registry),
        ToolContext("invalid-shape-test"),
        max_rounds=4,
        max_tool_calls=4,
        max_output_tokens=1_000,
        max_tool_result_tokens=2_000,
        max_context_tokens=10_000,
        thinking_effort="off",
        observer=observe,
    )

    assert result.stop_reason == "completed"
    assert result.tool_calls_used == 2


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


def test_large_tool_arguments_remain_exact_in_followup_context():
    arguments = json.dumps(
        {
            "path": "src/model.cpp",
            "new_text": "x" * 20_000,
        }
    )
    raw = {
        "id": "large-call",
        "type": "function",
        "function": {"name": "edit_file", "arguments": arguments},
    }
    plan = ToolCallPlan(raw, "large-call", "edit_file", {}, None, None)

    message = assistant_tool_message({"content": "", "tool_calls": [raw]}, [plan])

    assert message["tool_calls"][0]["function"]["arguments"] == arguments
