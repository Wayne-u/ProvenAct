import json

import pytest
from pydantic import BaseModel, field_validator

from app.runtime.tools.contracts import ToolContext, ToolRegistry, ToolResult, ToolSpec
from app.runtime.tools.execution_profile import serial_profile
from app.runtime.tools.loop import run_tool_loop
from app.runtime.tools.policy import PermissionRequest, PolicyEvaluation
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import FINAL_ANSWER_STREAM_MARKER, ToolLoopState


class EmptyInput(BaseModel):
    pass


def fields(_value: BaseModel):
    return []


class ApprovalPolicy:
    async def evaluate(self, _context, prepared):
        if prepared.spec.name == "risky":
            return PolicyEvaluation(
                "approval",
                "approval needed",
                requests=(
                    PermissionRequest(
                        "risky",
                        "approval needed",
                        "same-rule",
                        risk_types=("unknown_program",),
                        targets=("workspace",),
                        details={"argv": ["unknown"], "cwd": "."},
                    ),
                ),
            )
        return PolicyEvaluation("allow")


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
        return (
            {"content": f"{FINAL_ANSWER_STREAM_MARKER}finished"},
            {"input_tokens": 4, "output_tokens": 1},
        )


async def observe(_activity):
    return None


def context() -> ToolContext:
    return ToolContext("run")


@pytest.mark.asyncio
async def test_runtime_validates_once_and_policy_handler_share_normalized_parameters():
    validation_calls = 0
    policy_arguments = None
    handled_value = None

    class NormalizedInput(BaseModel):
        value: str

        @field_validator("value")
        @classmethod
        def normalize(cls, value: str) -> str:
            nonlocal validation_calls
            validation_calls += 1
            return value.strip().casefold()

    class CapturePolicy:
        async def evaluate(self, _context, prepared):
            nonlocal policy_arguments
            policy_arguments = prepared.arguments
            return PolicyEvaluation("allow")

    async def handler(_context, value):
        nonlocal handled_value
        handled_value = value.value
        return ToolResult({"value": value.value}, "done")

    runtime = ToolRuntime(
        ToolRegistry(
            [ToolSpec("normalize", "Normalize", "", NormalizedInput, handler, fields)]
        ),
        policy=CapturePolicy(),
    )
    prepared = runtime.prepare("normalize", {"value": "  Mixed CASE  "})
    decisions = await runtime.preflight(context(), [("call", prepared)])
    invoked = await runtime.invoke(context(), prepared, artifact_call_id="call")

    assert decisions["call"].action == "allow"
    assert validation_calls == 1
    assert policy_arguments == {"value": "mixed case"}
    assert handled_value == "mixed case"
    assert invoked.result.data == {"value": "mixed case"}


@pytest.mark.asyncio
async def test_runtime_routes_handler_progress_through_the_generic_observer():
    observed = []

    async def handler(context, _value):
        await context.report_progress("stdout", "partial output")
        return ToolResult({"ok": True}, "done")

    async def progress_observer(activity):
        observed.append(activity)

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("progress", "Progress", "", EmptyInput, handler, fields)])
    )
    prepared = runtime.prepare("progress", {})
    await runtime.invoke(
        context(),
        prepared,
        artifact_call_id="call-progress",
        progress_observer=progress_observer,
    )

    assert len(observed) == 1
    assert observed[0].phase == "progress"
    assert observed[0].call_id == "call-progress"
    assert observed[0].progress_channel == "stdout"
    assert observed[0].progress_text == "partial output"


@pytest.mark.asyncio
async def test_runtime_passes_verified_preflight_context_to_handler():
    seen = {}

    class PlanPolicy:
        def evaluate(self, _context, _prepared):
            return PolicyEvaluation("allow", execution_context={"plan": {"hash": "abc"}})

    async def handler(context, _value):
        seen.update(context.preflight)
        return ToolResult({"ok": True}, "done")

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("planned", "Planned", "", EmptyInput, handler, fields)]),
        policy=PlanPolicy(),
    )
    prepared = runtime.prepare("planned", {})
    decision = (await runtime.preflight(context(), [("call", prepared)]))["call"]
    await runtime.invoke(
        context(),
        prepared,
        artifact_call_id="call",
        preflight_context=decision.execution_context,
    )

    assert seen == {"plan": {"hash": "abc"}}


@pytest.mark.asyncio
async def test_approved_call_does_not_authorize_another_call_with_same_rule():
    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("risky", "Risky", "", EmptyInput, lambda *_: None, fields)]),
        policy=ApprovalPolicy(),
    )
    prepared = runtime.prepare("risky", {})

    decisions = await runtime.preflight(
        context(),
        [("first", prepared), ("second", prepared)],
        approved_call_ids=frozenset({"first"}),
    )

    assert decisions["first"].action == "allow"
    assert decisions["second"].action == "approval"


@pytest.mark.asyncio
async def test_changed_preflight_context_is_denied_after_approval():
    class ChangingPolicy:
        calls = 0

        def evaluate(self, _context, _prepared):
            self.calls += 1
            return PolicyEvaluation(
                "approval",
                "approval needed",
                requests=(PermissionRequest("shell", "approval", "rule"),),
                execution_context={"plan_sha256": str(self.calls)},
            )

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("risky", "Risky", "", EmptyInput, lambda *_: None, fields)]),
        policy=ChangingPolicy(),
    )
    prepared = runtime.prepare("risky", {})
    first = (await runtime.preflight(context(), [("call", prepared)]))["call"]
    changed = (
        await runtime.preflight(
            context(),
            [("call", prepared)],
            approved_call_ids=frozenset({"call"}),
            expected_contexts={"call": first.execution_context},
        )
    )["call"]

    assert changed.action == "deny"
    assert "计划已变化" in changed.reason


@pytest.mark.asyncio
async def test_guard_context_is_verified_independently_after_approval():
    class Guard:
        context = {"policy_hash": "a" * 64}

        def evaluate(self, *_args):
            return PolicyEvaluation(
                "approval",
                "loop approval",
                requests=(PermissionRequest("doom_loop", "loop", "guard-rule"),),
                execution_context=dict(self.context),
            )

    guard = Guard()
    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("risky", "Risky", "", EmptyInput, lambda *_: None, fields)]),
        call_guard=guard,
    )
    call = [("call", "risky", {}, "fingerprint", 3)]
    first = (await runtime.guard_calls(context(), call))["call"]
    allowed = (
        await runtime.guard_calls(
            context(),
            call,
            approved_call_ids=frozenset({"call"}),
            expected_contexts={"call": first.execution_context},
        )
    )["call"]

    assert allowed.action == "allow"
    assert allowed.execution_context == first.execution_context

    guard.context = {"policy_hash": "b" * 64}
    changed = (
        await runtime.guard_calls(
            context(),
            call,
            approved_call_ids=frozenset({"call"}),
            expected_contexts={"call": first.execution_context},
        )
    )["call"]
    assert changed.action == "deny"
    assert "上下文已变化" in changed.reason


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
    initial_state = ToolLoopState(
        [{"role": "user", "content": "run"}],
        resource_versions={"resource": "a" * 64},
    )
    first = await run_tool_loop(
        client,
        initial_state,
        runtime,
        context(),
        **loop_kwargs(),
    )

    assert first.stop_reason == "approval_required"
    assert invoked == 0
    assert client.calls == 1
    restored = ToolLoopState.from_dict(json.loads(json.dumps(first.state.to_dict())))
    assert restored.resource_versions == initial_state.resource_versions
    second = await run_tool_loop(
        client,
        restored,
        runtime,
        context(),
        approved_call_ids=frozenset({"call-risky"}),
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
        ToolSpec(
            "safe",
            "Safe",
            "",
            EmptyInput,
            handler,
            fields,
            execution=serial_profile(effect="mutating"),
        ),
        ToolSpec(
            "risky",
            "Risky",
            "",
            EmptyInput,
            handler,
            fields,
            execution=serial_profile(effect="mutating"),
        ),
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


@pytest.mark.asyncio
async def test_preflight_serializes_multiple_permission_requests_and_combined_grant():
    class BundlePolicy:
        async def evaluate(self, _context, _prepared):
            return PolicyEvaluation(
                "approval",
                "multiple permissions",
                requests=(
                    PermissionRequest(
                        "shell",
                        "shell command",
                        "shell-rule",
                        patterns=("Get-Item *",),
                    ),
                    PermissionRequest(
                        "external_directory_read",
                        "outside workspace",
                        "external-rule",
                        patterns=("C:/shared/**",),
                    ),
                ),
                execution_context={"plan_sha256": "a" * 64},
            )

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("risky", "Risky", "", EmptyInput, lambda *_: None, fields)]),
        policy=BundlePolicy(),
    )
    prepared = runtime.prepare("risky", {})
    pending = await runtime.preflight(context(), [("call", prepared)])
    evaluation = pending["call"]

    assert evaluation.action == "approval"
    assert [item["permission"] for item in evaluation.to_dict()["requests"]] == [
        "shell",
        "external_directory_read",
    ]
    assert evaluation.to_dict()["execution_context"]["plan_sha256"] == "a" * 64
    allowed = await runtime.preflight(
        context(),
        [("call", prepared)],
        approved_call_ids=frozenset({"call"}),
    )
    assert allowed["call"].action == "allow"
