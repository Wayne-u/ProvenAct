import pytest
from pydantic import BaseModel

from app.runtime.doom_loop import DoomLoopGuard
from app.runtime.tool_contracts import ToolRegistry, ToolResult, ToolSpec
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


async def _run(runtime: ToolRuntime, names: list[str], state=None, **kwargs):
    async def observe(_activity):
        return None

    return await run_tool_loop(
        SequenceClient(names),
        state or ToolLoopState([{"role": "user", "content": "重复调用"}]),
        runtime,
        tool_context(),
        max_rounds=len(names),
        max_tool_calls=len(names),
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        **kwargs,
    )


@pytest.mark.asyncio
async def test_third_identical_call_requires_approval_before_execution():
    invocations = 0

    async def handler(_context, _value):
        nonlocal invocations
        invocations += 1
        return ToolResult({}, "done")

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("repeat", "Repeat", "", EmptyInput, handler, lambda _: [])]),
        call_guard=DoomLoopGuard("ask"),
    )
    result = await _run(runtime, ["repeat", "repeat", "repeat"])

    assert result.stop_reason == "approval_required"
    assert invocations == 2
    assert result.tool_calls_used == 2
    assert result.state.pending_approvals[0]["requests"][0]["permission"] == "doom_loop"


@pytest.mark.asyncio
async def test_explicit_conversation_grant_allows_repeated_call():
    invocations = 0

    async def handler(_context, _value):
        nonlocal invocations
        invocations += 1
        return ToolResult({}, "done")

    pending_runtime = ToolRuntime(
        ToolRegistry([ToolSpec("repeat", "Repeat", "", EmptyInput, handler, lambda _: [])]),
        call_guard=DoomLoopGuard("ask"),
    )
    pending = await _run(pending_runtime, ["repeat", "repeat", "repeat"])
    pattern = pending.state.pending_approvals[0]["requests"][0]["always_patterns"][0]
    granted_runtime = ToolRuntime(
        pending_runtime.registry,
        call_guard=DoomLoopGuard("ask", (pattern,)),
    )
    resumed = await _run(
        granted_runtime,
        ["unused", "unused", "unused"],
        pending.state,
    )

    assert resumed.stop_reason == "budget_exhausted"
    assert invocations == 3


@pytest.mark.asyncio
async def test_doom_loop_approval_carries_project_policy_hash():
    async def handler(_context, _value):
        return ToolResult({}, "done")

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("repeat", "Repeat", "", EmptyInput, handler, lambda _: [])]),
        call_guard=DoomLoopGuard("ask", policy_hash="a" * 64),
    )

    result = await _run(runtime, ["repeat", "repeat", "repeat"])

    assert result.state.pending_preflights["call-3"]["execution_context"] == {
        "policy_hash": "a" * 64
    }


@pytest.mark.asyncio
async def test_mutation_does_not_reset_call_fingerprint_counts():
    async def handler(_context, _value):
        return ToolResult({}, "done")

    runtime = ToolRuntime(
        ToolRegistry(
            [
                ToolSpec("check", "Check", "", EmptyInput, handler, lambda _: []),
                ToolSpec(
                    "mutate",
                    "Mutate",
                    "",
                    EmptyInput,
                    handler,
                    lambda _: [],
                    effect="mutating",
                ),
            ]
        ),
        call_guard=DoomLoopGuard("ask"),
    )
    result = await _run(runtime, ["check", "mutate", "check", "check"])

    assert result.stop_reason == "approval_required"
    assert result.tool_calls_used == 3
