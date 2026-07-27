import pytest

from app.runtime.context import serialized_tokens
from app.runtime.tools.context import (
    ToolContextBuffer,
    ToolContextExhausted,
    build_context_buffer,
)
from app.runtime.tools.state import ToolLoopState


def _tool_group(call_id: str, content: str):
    return (
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": call_id,
                    "function": {"name": "read", "arguments": "{}"},
                }
            ],
        },
        [{"role": "tool", "tool_call_id": call_id, "content": content}],
    )


def test_tool_context_rejects_incomplete_multi_call_group():
    buffer = ToolContextBuffer(
        [{"role": "user", "content": "current"}],
        max_context_tokens=1_000,
        max_tool_tokens=1_000,
    )
    assistant = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "call-1", "function": {"name": "read", "arguments": "{}"}},
            {"id": "call-2", "function": {"name": "read", "arguments": "{}"}},
        ],
    }

    with pytest.raises(ValueError, match="缺少对应结果"):
        buffer.add_group(
            assistant,
            [{"role": "tool", "tool_call_id": "call-1", "content": "partial"}],
            context_keys=set(),
            kind="text",
        )


def test_tool_context_never_silently_reclaims_history():
    messages = [{"role": "system", "content": "system"}]
    for index in range(4):
        messages.extend(
            [
                {"role": "user", "content": f"question-{index}"},
                {"role": "assistant", "content": f"answer-{index}"},
            ]
        )
    messages.append({"role": "user", "content": "current"})
    buffer = ToolContextBuffer(
        messages,
        max_context_tokens=100_000,
        max_tool_tokens=10_000,
    )
    assistant, results = _tool_group("call-1", "result" * 200)
    buffer.max_context_tokens = serialized_tokens([*messages, assistant, *results]) - 1

    buffer.add_group(assistant, results, context_keys=set(), kind="text")

    with pytest.raises(ToolContextExhausted, match="tool_context_exhausted"):
        buffer.ensure_within_limits()
    assert len(buffer.history) == 4
    assert len(buffer.groups) == 1


def test_tool_context_never_silently_drops_complete_groups():
    buffer = ToolContextBuffer(
        [{"role": "user", "content": "current"}],
        max_context_tokens=100_000,
        max_tool_tokens=1,
    )
    first = _tool_group("call-1", "same-size-result" * 20)
    second = _tool_group("call-2", "same-size-result" * 20)

    buffer.add_group(*first, context_keys={"document:one"}, kind="text")
    buffer.add_group(*second, context_keys={"document:one"}, kind="text")

    with pytest.raises(ToolContextExhausted, match="tool_context_exhausted"):
        buffer.ensure_within_limits()
    assert [group.messages[0]["tool_calls"][0]["id"] for group in buffer.groups] == [
        "call-1",
        "call-2",
    ]


def test_tool_context_tokens_include_assistant_arguments_and_results():
    buffer = ToolContextBuffer(
        [{"role": "user", "content": "current"}],
        max_context_tokens=100_000,
        max_tool_tokens=100_000,
    )
    assistant, results = _tool_group("call-1", "result")
    assistant["tool_calls"][0]["function"]["arguments"] = "x" * 2_000
    buffer.add_group(assistant, results, context_keys=set(), kind="text")

    assert buffer.tool_tokens == serialized_tokens([assistant, *results])


def test_l3_recomputes_tool_capacity_from_compacted_initial_context():
    assistant, results = _tool_group("call-1", "result" * 200)
    state = ToolLoopState(
        [{"role": "user", "content": "before-compaction" * 1_000}],
        groups=[
            {
                "seq": 1,
                "assistant": assistant,
                "results": results,
                "internal_messages": [],
                "context_keys": [],
                "kind": "text",
            }
        ],
    )
    before = build_context_buffer(
        state,
        max_context_tokens=10_000,
        max_tool_tokens=1,
    )
    with pytest.raises(ToolContextExhausted, match="工具组超过"):
        before.ensure_within_limits()

    state.initial_messages = [{"role": "user", "content": "after L3"}]
    state.context_epoch = 1
    after = build_context_buffer(
        state,
        max_context_tokens=10_000,
        max_tool_tokens=1,
    )

    after.ensure_within_limits()
    assert after.tool_tokens > 1
