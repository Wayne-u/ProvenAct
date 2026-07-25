import json

from app.features.chat.context.memory import ContextTail
from app.features.chat.context.tail import (
    ExecutionRef,
    apply_tail_to_state,
    compact_tail,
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
        "seq": seq,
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
        "fixed_tokens": 0,
        "soft_limit": 1,
        "target_limit": 1,
        "mandatory_limit": 85_000,
        "hard_limit": 100_000,
        "recent_protected_groups": 5,
        "minimum_savings_ratio": 0,
    }
    options.update(overrides)
    return compact_tail(tail, **options)


def _receipt_payload(group) -> dict:
    return json.loads(group.assistant["content"])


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


def test_pressure_compaction_replaces_old_pairs_with_non_executable_receipts():
    tail = tail_from_state([_group(index) for index in range(1, 11)], {})

    result = _compact(tail)

    assert result.changed
    assert all(group.state == "receipt" for group in result.tail.groups[:5])
    assert all(group.state == "raw" for group in result.tail.groups[-5:])
    for group in result.tail.groups[:5]:
        assert "tool_calls" not in group.assistant
        assert group.results == []
    for group in result.tail.groups[-5:]:
        assert group.assistant["tool_calls"][0]["id"] == group.results[0]["tool_call_id"]
    receipt = _receipt_payload(result.tail.groups[0])
    assert receipt["context_record"] == "historical_tool_receipts"
    assert receipt["reuse_as_tool_arguments"] is False
    assert receipt["calls"][0]["result"] == {
        "receipt": True,
        "summary": "result-1",
        "trust": "untrusted",
    }


def test_soft_pressure_compaction_reaches_target():
    tail = tail_from_state(
        [_group(index, size=16_000) for index in range(1, 21)],
        {},
    )

    result = compact_tail(
        tail,
        fixed_tokens=0,
        soft_limit=32_000,
        target_limit=20_000,
        mandatory_limit=1_000_000,
        hard_limit=1_000_000,
        recent_protected_groups=5,
        minimum_savings_ratio=0.2,
    )

    assert result.before_tokens >= 32_000
    assert result.after_tokens <= 20_000
    assert (result.before_tokens - result.after_tokens) / result.before_tokens >= 0.2
    assert result.reason == "soft_pressure"


def test_sixty_four_small_calls_do_not_trigger_count_based_compaction():
    tail = ContextTail()
    compactions = 0
    for index in range(1, 65):
        group = tail_from_state([_group(index, size=100)], {}).groups[0]
        tail = ContextTail(groups=[*tail.groups, group])
        result = compact_tail(
            tail,
            fixed_tokens=20_000,
            soft_limit=round(256_000 * 0.60),
            target_limit=round(256_000 * 0.35),
            mandatory_limit=round(256_000 * 0.85),
            hard_limit=256_000,
            recent_protected_groups=5,
            minimum_savings_ratio=0.20,
        )
        tail = result.tail
        compactions += int(result.changed)

    assert compactions <= 2
    assert all(group.state == "raw" for group in tail.groups)


def test_pressure_compaction_starts_with_oldest_eligible_group():
    groups = [
        _group(1, context_key="file:a"),
        _group(2, context_key="file:b"),
        _group(3, context_key="file:a"),
        _group(4),
    ]
    tail = tail_from_state(groups, {})

    result = _compact(
        tail,
        target_limit=tail_token_count(tail) - 100,
        recent_protected_groups=1,
    )

    assert result.tail.groups[0].state == "receipt"
    assert result.tail.groups[1].state == "raw"


def test_soft_pressure_keeps_prefix_when_savings_are_too_small():
    tail = tail_from_state([_group(index, size=20) for index in range(1, 4)], {})
    original = tail.model_dump_json()

    result = _compact(
        tail,
        recent_protected_groups=1,
        minimum_savings_ratio=1,
    )

    assert not result.changed
    assert result.tail.model_dump_json() == original


def test_soft_pressure_protects_unverified_changes():
    tail = tail_from_state(
        [_group(1, kind="file_change"), *[_group(index) for index in range(2, 8)]],
        {},
    )

    result = _compact(tail, recent_protected_groups=2)

    assert result.tail.groups[0].state == "raw"
    assert any(group.state == "receipt" for group in result.tail.groups[1:-2])


def test_soft_pressure_protects_unresolved_errors():
    tail = tail_from_state(
        [
            _group(1, failed=True, tool_name="search_code"),
            *[_group(index) for index in range(2, 8)],
        ],
        {},
    )

    result = _compact(tail, recent_protected_groups=2)

    assert result.tail.groups[0].state == "raw"


def test_success_on_another_file_does_not_release_failed_edit():
    failed = _edit_group(1, failed=True)
    failed_arguments = json.loads(failed["assistant"]["tool_calls"][0]["function"]["arguments"])
    failed_arguments["path"] = "src/failed.cpp"
    failed["assistant"]["tool_calls"][0]["function"]["arguments"] = json.dumps(failed_arguments)
    succeeded = _edit_group(2, size=10)
    succeeded_arguments = json.loads(
        succeeded["assistant"]["tool_calls"][0]["function"]["arguments"]
    )
    succeeded_arguments["path"] = "src/other.cpp"
    succeeded["assistant"]["tool_calls"][0]["function"]["arguments"] = json.dumps(
        succeeded_arguments
    )
    succeeded_payload = json.loads(succeeded["results"][0]["content"])
    succeeded_payload["files"][0]["path"] = "src/other.cpp"
    succeeded["results"][0]["content"] = json.dumps(succeeded_payload)
    tail = tail_from_state(
        [failed, succeeded, *[_group(index, size=100) for index in range(3, 9)]],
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
    assert "tool_calls" not in edit.assistant
    receipt = _receipt_payload(edit)
    call = receipt["calls"][0]
    assert call["tool"] == "edit_file"
    assert call["operation"] == "create"
    assert call["path"] == "src/model.cpp"
    assert call["result"]["summary"] == "file updated"
    assert "sha256" not in json.dumps(receipt)
    assert "new_text" not in json.dumps(receipt)
    restored = ContextTail.model_validate_json(result.tail.model_dump_json())
    assert restored.model_dump_json() == result.tail.model_dump_json()


def test_failed_edit_receipt_compacts_original_arguments():
    failed = _edit_group(1, failed=True)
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
    receipt = _receipt_payload(failed_receipt)
    call = receipt["calls"][0]
    assert call["tool"] == "edit_file"
    assert call["operation"] == "create"
    assert call["path"] == "src/model.cpp"
    assert call["result"]["status"] == "failed"
    assert call["result"]["reason"] == "broken"
    assert "new_text" not in json.dumps(receipt)
    assert result.before_tokens - result.after_tokens > 10_000


def test_mandatory_pressure_receipts_protected_groups():
    tail = tail_from_state([_group(index) for index in range(1, 6)], {})

    result = _compact(tail, mandatory_limit=1, hard_limit=100_000)

    assert result.changed
    assert result.reason == "mandatory_pressure"
    assert any(group.state == "receipt" for group in result.tail.groups)


def test_pressure_compaction_can_shrink_existing_failed_edit_receipt():
    failed = _edit_group(1, failed=True)
    failed["state"] = "receipt"
    tail = tail_from_state([failed, *[_group(index, size=100) for index in range(2, 8)]], {})

    result = _compact(tail, recent_protected_groups=2, hard_limit=5_000)

    assert result.tail.groups[0].state == "receipt"
    receipt = _receipt_payload(result.tail.groups[0])
    assert receipt["context_record"] == "historical_tool_receipts"
    assert "new_text" not in json.dumps(receipt)


def test_failed_edit_storm_no_longer_poison_tool_hard_limit():
    groups = [_edit_group(index, failed=True) for index in range(1, 13)]
    tail = tail_from_state(groups, {})

    result = compact_tail(
        tail,
        fixed_tokens=0,
        soft_limit=32_000,
        target_limit=20_000,
        mandatory_limit=40_000,
        hard_limit=48_000,
        recent_protected_groups=5,
        minimum_savings_ratio=0.20,
    )

    assert result.before_tokens > 48_000
    assert result.after_tokens <= 48_000
    assert result.reason == "hard_limit"
    for group in result.tail.groups:
        if group.state == "receipt":
            assert "tool_calls" not in group.assistant
            assert "new_text" not in json.dumps(_receipt_payload(group))


def test_receipts_round_trip_without_regeneration():
    state = [_group(index) for index in range(1, 4)]
    tail = tail_from_state(state, {})
    compacted = _compact(tail, recent_protected_groups=1).tail
    apply_tail_to_state(compacted, state)

    restored = ContextTail.model_validate_json(compacted.model_dump_json())
    assert restored.model_dump_json() == compacted.model_dump_json()
    assert state[0]["results"] == []
    assert state[0]["assistant"]["content"] == compacted.groups[0].assistant["content"]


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
    receipt = _receipt_payload(compacted.groups[0])["calls"][0]["result"]

    assert receipt["execution_id"] == "execution-1"
    assert receipt["artifact_id"] == "call-1.json"
