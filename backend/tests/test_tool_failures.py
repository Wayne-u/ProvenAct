import json

import pytest
from pydantic import BaseModel

from app.runtime.tool_contracts import (
    ToolInputError,
    ToolRegistry,
    ToolResult,
    ToolSpec,
)
from app.runtime.tool_loop import run_tool_loop
from app.runtime.tool_runtime import ToolRuntime
from app.runtime.tool_state import ToolLoopState
from tests.tool_runtime_support import tool_context


class EmptyInput(BaseModel):
    pass


class SequenceClient:
    def __init__(self, names: list[str]) -> None:
        self.names = names
        self.calls = 0

    async def tool_decision_with_usage(self, *_args, **_kwargs):
        name = self.names[self.calls]
        self.calls += 1
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": f"call-{self.calls}",
                    "function": {"name": name, "arguments": "{}"},
                }
            ],
        }, {}


async def _run(runtime: ToolRuntime, names: list[str]):
    async def observe(_activity):
        return None

    return await run_tool_loop(
        SequenceClient(names),
        ToolLoopState([{"role": "user", "content": "重复失败"}]),
        runtime,
        tool_context(),
        max_rounds=len(names),
        max_tool_calls=len(names),
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )


@pytest.mark.asyncio
async def test_tool_loop_stops_after_same_tool_failure_repeats():
    invocations = 0

    async def fail(_context, _value):
        nonlocal invocations
        invocations += 1
        raise ToolInputError("同一输入无法执行")

    runtime = ToolRuntime(
        ToolRegistry(
            [
                ToolSpec(
                    "fail",
                    "失败工具",
                    "始终失败",
                    EmptyInput,
                    fail,
                    lambda _value: [],
                )
            ]
        )
    )
    result = await _run(runtime, ["fail", "fail", "fail"])

    assert result.stop_reason == "policy_stop"
    assert result.stop_detail == "repeated_tool_failure:fail"
    assert result.tool_calls_used == 2
    assert invocations == 2
    payload = json.loads(result.state.groups[-1]["results"][0]["content"])
    assert payload == {
        "status": "failed",
        "reason": "同一输入无法执行",
        "retryable": False,
        "code": "repeated_tool_failure",
    }


@pytest.mark.asyncio
async def test_successful_mutation_resets_previous_failure_counts():
    failures = 0

    async def fail(_context, _value):
        nonlocal failures
        failures += 1
        raise ToolInputError("状态尚未满足")

    async def mutate(_context, _value):
        return ToolResult({}, "工作区已更新")

    runtime = ToolRuntime(
        ToolRegistry(
            [
                ToolSpec(
                    "check",
                    "检查",
                    "检查状态",
                    EmptyInput,
                    fail,
                    lambda _value: [],
                ),
                ToolSpec(
                    "mutate",
                    "修改",
                    "修改状态",
                    EmptyInput,
                    mutate,
                    lambda _value: [],
                    effect="mutating",
                ),
            ]
        )
    )
    result = await _run(runtime, ["check", "mutate", "check", "check"])

    assert result.stop_reason == "policy_stop"
    assert result.tool_calls_used == 4
    assert failures == 3
