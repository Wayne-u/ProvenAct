import pytest
from pydantic import BaseModel

from app.runtime.tools.doom_loop import DoomLoopGuard
from app.runtime.tools.contracts import ToolRegistry, ToolResult, ToolSpec
from app.runtime.tools.execution_profile import serial_profile
from app.runtime.tools.loop import run_tool_loop
from app.runtime.tools.policy import PermissionRequest, PolicyEvaluation
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import ToolLoopState
from tests.tool_runtime_support import tool_context


class EmptyInput(BaseModel):
    pass


class SequenceClient:
    def __init__(self, names: list[str]) -> None:
        self.names = names
        self.calls = 0

    async def tool_decision_with_usage(self, *_args, **_kwargs):
        name = self.names[self.calls] if self.calls < len(self.names) else "unused"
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

    assert result.state.pending_preflights["call-3"].guard["execution_context"] == {
        "policy_hash": "a" * 64
    }


@pytest.mark.asyncio
async def test_intervening_mutation_resets_consecutive_call_count():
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
                    execution=serial_profile(effect="mutating"),
                ),
            ]
        ),
        call_guard=DoomLoopGuard("ask"),
    )
    result = await _run(runtime, ["check", "mutate", "check", "check"])

    assert result.stop_reason == "budget_exhausted"
    assert result.tool_calls_used == 4


@pytest.mark.asyncio
async def test_three_step_read_cycle_requires_approval():
    async def handler(_context, _value):
        return ToolResult({}, "done")

    runtime = ToolRuntime(
        ToolRegistry(
            [
                ToolSpec(name, name, "", EmptyInput, handler, lambda _: [])
                for name in ("first", "second", "third")
            ]
        ),
        call_guard=DoomLoopGuard("ask"),
    )
    result = await _run(runtime, ["first", "second", "third"] * 3)

    assert result.stop_reason == "approval_required"
    assert result.tool_calls_used == 6
    assert result.state.pending_calls[0]["function"]["name"] == "first"


@pytest.mark.asyncio
async def test_resume_verifies_guard_and_tool_preflight_contexts_separately():
    seen = {}

    class ThirdCallPolicy:
        calls = 0

        def evaluate(self, _context, _prepared):
            self.calls += 1
            context = {"plan_sha256": "b" * 64}
            if self.calls >= 3:
                return PolicyEvaluation(
                    "approval",
                    "tool approval",
                    requests=(PermissionRequest("shell", "tool", "tool-rule"),),
                    execution_context=context,
                )
            return PolicyEvaluation("allow", execution_context=context)

    async def handler(context, _value):
        seen.update(context.preflight)
        return ToolResult({}, "done")

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("repeat", "Repeat", "", EmptyInput, handler, lambda _: [])]),
        policy=ThirdCallPolicy(),
        call_guard=DoomLoopGuard("ask", policy_hash="a" * 64),
    )
    pending = await _run(runtime, ["repeat", "repeat", "repeat"])
    resumed = await _run(
        runtime,
        ["unused", "unused", "unused"],
        pending.state,
        approved_call_ids=frozenset({"call-3"}),
    )

    assert resumed.stop_reason == "budget_exhausted"
    assert seen == {"policy_hash": "a" * 64, "plan_sha256": "b" * 64}
