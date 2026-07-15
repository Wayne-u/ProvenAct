import json

import pytest
from pydantic import BaseModel

from app.runtime.tool_contracts import ToolContext, ToolRegistry, ToolResult, ToolSpec
from app.runtime.tool_loop import run_tool_loop
from app.runtime.tool_policy import PolicyDecision
from app.runtime.tool_runtime import ToolRuntime
from app.runtime.tool_state import ToolLoopState


class EmptyInput(BaseModel):
    pass


def fields(_value: BaseModel):
    return []


class ApprovalPolicy:
    def evaluate(self, _context, prepared):
        if prepared.spec.name == "risky":
            return PolicyDecision(
                "approval",
                "approval needed",
                "same-rule",
                ("unknown_program",),
                ("workspace",),
                {"argv": ["unknown"], "cwd": "."},
            )
        return PolicyDecision("allow")


class Client:
    calls = 0

    async def tool_decision_with_usage(self, *_args, **_kwargs):
        self.calls += 1
        if self.calls == 1:
            return (
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-risky",
                            "function": {"name": "risky", "arguments": "{}"},
                        }
                    ],
                },
                {"input_tokens": 10, "output_tokens": 2},
            )
        return ({"content": "finished"}, {"input_tokens": 4, "output_tokens": 1})


async def observe(_activity):
    return None


def context() -> ToolContext:
    return ToolContext("run", "kb", [], "profile", "chat")


def loop_kwargs():
    return {
        "max_rounds": 3,
        "max_tool_calls": 3,
        "max_output_tokens": 100,
        "max_tool_result_tokens": 1_000,
        "max_context_tokens": 10_000,
        "thinking_effort": "off",
        "observer": observe,
    }


@pytest.mark.asyncio
async def test_approval_pauses_before_side_effect_and_resumes_without_new_decision():
    invoked = 0

    async def risky(_context, _value):
        nonlocal invoked
        invoked += 1
        return ToolResult({"ok": True}, "done")

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("risky", "Risky", "", EmptyInput, risky, fields)]),
        policy=ApprovalPolicy(),
    )
    client = Client()
    first = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "run"}]),
        runtime,
        context(),
        **loop_kwargs(),
    )

    assert first.stop_reason == "approval_required"
    assert invoked == 0
    assert client.calls == 1
    restored = ToolLoopState.from_dict(json.loads(json.dumps(first.state.to_dict())))
    second = await run_tool_loop(
        client,
        restored,
        runtime,
        context(),
        approved_rules=frozenset({"same-rule"}),
        **loop_kwargs(),
    )

    assert second.stop_reason == "completed"
    assert second.content == "finished"
    assert invoked == 1
    assert client.calls == 2


@pytest.mark.asyncio
async def test_rejected_approval_becomes_structured_tool_result():
    invoked = 0

    async def risky(_context, _value):
        nonlocal invoked
        invoked += 1
        return ToolResult({}, "done")

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("risky", "Risky", "", EmptyInput, risky, fields)]),
        policy=ApprovalPolicy(),
    )
    client = Client()
    first = await run_tool_loop(
        client,
        ToolLoopState([{"role": "user", "content": "run"}]),
        runtime,
        context(),
        **loop_kwargs(),
    )
    second = await run_tool_loop(
        client,
        first.state,
        runtime,
        context(),
        rejected_call_ids=frozenset({"call-risky"}),
        **loop_kwargs(),
    )

    assert invoked == 0
    assert second.content == "finished"
    tool_message = next(item for item in second.messages if item["role"] == "tool")
    assert json.loads(tool_message["content"])["status"] == "denied"


@pytest.mark.asyncio
async def test_batch_preflight_prevents_safe_mutation_before_risky_approval():
    invoked: list[str] = []

    async def handler(_context, value):
        invoked.append(value.__class__.__name__)
        return ToolResult({}, "done")

    specs = [
        ToolSpec("safe", "Safe", "", EmptyInput, handler, fields, effect="mutating"),
        ToolSpec("risky", "Risky", "", EmptyInput, handler, fields, effect="mutating"),
    ]
    runtime = ToolRuntime(ToolRegistry(specs), policy=ApprovalPolicy())

    class BatchClient:
        async def tool_decision_with_usage(self, *_args, **_kwargs):
            return (
                {
                    "tool_calls": [
                        {"id": "safe", "function": {"name": "safe", "arguments": "{}"}},
                        {"id": "risky", "function": {"name": "risky", "arguments": "{}"}},
                    ]
                },
                {},
            )

    result = await run_tool_loop(
        BatchClient(),
        ToolLoopState([{"role": "user", "content": "run"}]),
        runtime,
        context(),
        **loop_kwargs(),
    )

    assert result.stop_reason == "approval_required"
    assert invoked == []
