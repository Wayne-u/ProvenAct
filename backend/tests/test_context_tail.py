import json

import pytest
from pydantic import ValidationError

from app.features.chat.context.tail import (
    ContextTail,
    ExecutionRef,
    TailGroup,
    tail_from_state,
    tail_token_count,
)
from app.runtime.context import serialized_tokens


def _assistant(call_id: str = "call-1") -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "function": {"name": "read_file", "arguments": "{}"},
            }
        ],
    }


def _result(call_id: str = "call-1") -> dict:
    return {
        "role": "tool",
        "tool_call_id": call_id,
        "content": json.dumps({"summary": "读取完成", "text": "原始内容"}),
    }


def _group(seq: int = 1) -> TailGroup:
    assistant = _assistant()
    result = _result()
    return TailGroup(
        seq=seq,
        assistant=assistant,
        results=[result],
        context_keys=["file:README.md"],
        kind="evidence",
        tool_names=["read_file"],
        token_count=serialized_tokens([assistant, result]),
        execution_ids=["execution-1"],
    )


def test_tail_from_state_keeps_raw_tool_pair_and_execution_refs():
    state = [
        {
            "seq": 7,
            "assistant": _assistant(),
            "results": [_result()],
            "internal_messages": [{"role": "user", "content": "活动 Skill 正文"}],
            "context_keys": ["file:README.md"],
            "kind": "evidence",
        }
    ]
    tail = tail_from_state(
        state,
        {"call-1": ExecutionRef("execution-1", True)},
    )

    assert tail.groups[0].seq == 7
    assert tail.groups[0].assistant == state[0]["assistant"]
    assert tail.groups[0].results == state[0]["results"]
    assert tail.groups[0].internal_messages == state[0]["internal_messages"]
    assert tail.groups[0].execution_ids == ["execution-1"]
    assert tail.groups[0].artifact_execution_ids == ["execution-1"]
    assert tail_token_count(tail) == serialized_tokens(
        [state[0]["assistant"], *state[0]["results"], *state[0]["internal_messages"]]
    )


def test_tail_rejects_receipts_and_incomplete_tool_pairs():
    group = _group().model_dump(mode="json")
    group["state"] = "receipt"
    with pytest.raises(ValidationError, match="extra_forbidden"):
        TailGroup.model_validate(group)

    group = _group().model_dump(mode="json")
    group["results"] = []
    group["token_count"] = serialized_tokens([group["assistant"]])
    with pytest.raises(ValidationError, match="工具调用与结果不完整"):
        TailGroup.model_validate(group)


def test_tail_rejects_duplicate_or_out_of_order_sequences():
    with pytest.raises(ValidationError, match="严格递增"):
        ContextTail(groups=[_group(2), _group(1)])
    with pytest.raises(ValidationError, match="严格递增"):
        ContextTail(groups=[_group(1), _group(1)])


def test_tail_rejects_token_count_drift():
    group = _group().model_dump(mode="json")
    group["token_count"] += 1
    with pytest.raises(ValidationError, match="token_count"):
        TailGroup.model_validate(group)
