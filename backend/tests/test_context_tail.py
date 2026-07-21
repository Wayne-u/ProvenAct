import json

import pytest

from app.features.chat.context.memory import ContextTail
from app.features.chat.context.tail import (
    ExecutionRef,
    ToolContextExhausted,
    apply_tail_to_state,
    microcompact_tail,
    tail_from_state,
    tail_token_count,
)
from app.runtime.context import serialized_tokens


def _group(
    seq: int,
    *,
    kind: str = "text",
    context_key: str = "",
    size: int = 2_000,
    failed: bool = False,
    tool_name: str = "",
) -> dict:
    call_id = f"call-{seq}"
    payload = (
        {"status": "failed", "reason": "broken", "detail": "x" * size}
        if failed
        else {"summary": f"result-{seq}", "text": "x" * size}
    )
    return {
        "assistant": {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": call_id,
                    "function": {
                        "name": tool_name
                        or ("edit_file" if kind == "file_change" else "read_file"),
                        "arguments": "{}",
                    },
                }
            ],
        },
        "results": [
            {
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps(payload),
            }
        ],
        "context_keys": [context_key] if context_key else [],
        "kind": kind,
    }


def _compact(tail: ContextTail, **overrides):
    options = {
        "trigger_tokens": 1,
        "trigger_calls": 1,
        "target_tokens": 1,
        "recent_protected_groups": 5,
        "minimum_savings": 0,
        "hard_limit": 100_000,
    }
    options.update(overrides)
    return microcompact_tail(tail, **options)


def _edit_group(seq: int, *, size: int = 60_000, failed: bool = False) -> dict:
    group = _group(seq, kind="file_change", failed=failed)
    new_text = "\n".join(
        f"int model_value_{index} = {index};" for index in range(max(1, size // 28))
    )
    group["assistant"]["tool_calls"][0]["function"]["arguments"] = json.dumps(
        {
            "operation": "create",
            "path": "src/model.cpp",
            "old_text": "",
            "new_text": new_text,
            "sha256": "",
        }
    )
    if not failed:
        group["results"][0]["content"] = json.dumps(
            {
                "summary": "file updated",
                "files": [
                    {
                        "path": "src/model.cpp",
                        "operation": "create",
                        "sha256": "a" * 64,
                    }
                ],
            }
        )
    return group


def test_tail_materializes_complete_groups_and_artifact_execution_ids():
    state = [_group(1)]
    tail = tail_from_state(
        state,
        {"call-1": ExecutionRef("execution-1", True)},
    )

    group = tail.groups[0]
    assert group.seq == 1
    assert group.tool_names == ["read_file"]
    assert group.artifact_execution_ids == ["execution-1"]
    assert group.token_count == serialized_tokens([group.assistant, *group.results])
    assert tail_token_count(tail) == group.token_count


def test_microcompaction_preserves_pairs_and_recent_five_groups():
    tail = tail_from_state([_group(index) for index in range(1, 11)], {})

    result = _compact(tail)

    assert result.changed
    assert all(group.state == "receipt" for group in result.tail.groups[:5])
    assert all(group.state == "raw" for group in result.tail.groups[-5:])
    for group in result.tail.groups:
        assert group.assistant["tool_calls"][0]["id"] == group.results[0]["tool_call_id"]
    receipt = json.loads(result.tail.groups[0].results[0]["content"])
    assert receipt == {
        "receipt": True,
        "summary": "result-1",
        "trust": "untrusted",
    }


def test_microcompaction_reaches_twenty_thousand_token_target():
    tail = tail_from_state(
        [_group(index, size=16_000) for index in range(1, 21)],
        {},
    )

    result = microcompact_tail(
        tail,
        trigger_tokens=32_000,
        trigger_calls=12,
        target_tokens=20_000,
        recent_protected_groups=5,
        minimum_savings=12_000,
        hard_limit=48_000,
    )

    assert result.before_tokens >= 32_000
    assert result.after_tokens <= 20_000
    assert result.before_tokens - result.after_tokens >= 12_000


def test_microcompaction_triggers_at_twelve_compactable_calls():
    tail = tail_from_state(
        [_group(index, size=100) for index in range(1, 18)],
        {},
    )

    result = microcompact_tail(
        tail,
        trigger_tokens=32_000,
        trigger_calls=12,
        target_tokens=1,
        recent_protected_groups=5,
        minimum_savings=0,
        hard_limit=48_000,
    )

    assert result.changed


def test_microcompaction_prefers_superseded_context_keys():
    groups = [
        _group(1, context_key="file:a"),
        _group(2, context_key="file:b"),
        _group(3, context_key="file:a"),
        _group(4),
    ]
    tail = tail_from_state(groups, {})

    result = _compact(
        tail,
        target_tokens=tail_token_count(tail) - 100,
        recent_protected_groups=1,
    )

    assert result.tail.groups[0].state == "receipt"
    assert result.tail.groups[1].state == "raw"


def test_microcompaction_keeps_prefix_when_savings_are_too_small():
    tail = tail_from_state([_group(index, size=20) for index in range(1, 4)], {})
    original = tail.model_dump_json()

    result = _compact(
        tail,
        recent_protected_groups=1,
        minimum_savings=100_000,
    )

    assert not result.changed
    assert result.tail.model_dump_json() == original


def test_microcompaction_protects_unverified_changes():
    tail = tail_from_state(
        [_group(1, kind="file_change"), *[_group(index) for index in range(2, 8)]],
        {},
    )

    result = _compact(tail, recent_protected_groups=2)

    assert result.tail.groups[0].state == "raw"
    assert any(group.state == "receipt" for group in result.tail.groups[1:-2])


def test_microcompaction_protects_unresolved_errors():
    tail = tail_from_state(
        [
            _group(1, failed=True, tool_name="search_code"),
            *[_group(index) for index in range(2, 8)],
        ],
        {},
    )

    result = _compact(tail, recent_protected_groups=2)

    assert result.tail.groups[0].state == "raw"


def test_successful_execution_releases_older_file_changes():
    groups = [
        _group(1, kind="file_change"),
        _group(2, kind="execution", tool_name="shell"),
        *[_group(index) for index in range(3, 9)],
    ]
    groups[1]["results"][0]["content"] = json.dumps({"summary": "tests passed", "exit_code": 0})
    tail = tail_from_state(groups, {})

    result = _compact(tail, recent_protected_groups=2)

    assert result.tail.groups[0].state == "receipt"


def test_verified_edit_receipt_compacts_large_arguments_and_round_trips():
    groups = [
        _edit_group(1),
        _group(2, kind="execution", tool_name="shell"),
        *[_group(index, size=100) for index in range(3, 9)],
    ]
    groups[1]["results"][0]["content"] = json.dumps({"summary": "tests passed", "exit_code": 0})
    tail = tail_from_state(groups, {})

    result = _compact(tail, recent_protected_groups=2)

    assert result.changed
    assert result.before_tokens - result.after_tokens > 10_000
    edit = result.tail.groups[0]
    assert edit.state == "receipt"
    arguments = json.loads(edit.assistant["tool_calls"][0]["function"]["arguments"])
    assert arguments == {
        "operation": "create",
        "path": "src/model.cpp",
        "sha256": "a" * 64,
        "audit": "tool_execution",
    }
    assert "new_text" not in arguments
    assert "old_text" not in arguments
    restored = ContextTail.model_validate_json(result.tail.model_dump_json())
    assert restored.model_dump_json() == result.tail.model_dump_json()


def test_failed_edit_receipt_keeps_original_arguments():
    failed = _edit_group(1, failed=True)
    original_arguments = failed["assistant"]["tool_calls"][0]["function"]["arguments"]
    groups = [
        failed,
        _edit_group(2, size=10),
        _group(3, kind="execution", tool_name="shell"),
        *[_group(index, size=100) for index in range(4, 10)],
    ]
    groups[2]["results"][0]["content"] = json.dumps({"summary": "tests passed", "exit_code": 0})
    tail = tail_from_state(groups, {})

    result = _compact(tail, recent_protected_groups=2)

    failed_receipt = result.tail.groups[0]
    assert failed_receipt.state == "receipt"
    assert failed_receipt.assistant["tool_calls"][0]["function"]["arguments"] == original_arguments


def test_microcompaction_fails_when_protected_groups_exceed_hard_limit():
    tail = tail_from_state([_group(index) for index in range(1, 6)], {})

    with pytest.raises(ToolContextExhausted, match="tool_context_exhausted"):
        _compact(tail, hard_limit=1)


def test_receipts_round_trip_without_regeneration():
    state = [_group(index) for index in range(1, 4)]
    tail = tail_from_state(state, {})
    compacted = _compact(tail, recent_protected_groups=1).tail
    apply_tail_to_state(compacted, state)

    restored = ContextTail.model_validate_json(compacted.model_dump_json())
    assert restored.model_dump_json() == compacted.model_dump_json()
    assert state[0]["results"][0]["content"] == compacted.groups[0].results[0]["content"]


def test_artifact_receipt_exposes_execution_id_for_read_tool_output():
    state = [_group(1)]
    state[0]["results"][0]["content"] = json.dumps(
        {
            "summary": "complete output",
            "artifact_path": "runs/run-1/tools/call-1.json",
            "text": "x" * 2_000,
        }
    )
    tail = tail_from_state(
        state,
        {"call-1": ExecutionRef("execution-1", True)},
    )

    compacted = _compact(tail, recent_protected_groups=0).tail
    receipt = json.loads(compacted.groups[0].results[0]["content"])

    assert receipt["execution_id"] == "execution-1"
    assert receipt["artifact_id"] == "call-1.json"
