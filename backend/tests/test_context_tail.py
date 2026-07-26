import json

import pytest

from app.features.chat.context.memory import ContextTail
from app.features.chat.context.tail import (
    ExecutionRef,
    apply_tail_to_state,
    compact_tail,
    tail_from_state,
    tail_token_count,
)
from app.runtime.context import serialized_tokens
from app.runtime.tools.context import ToolContextExhausted


def _group(
    seq: int,
    *,
    tool: str = "read_file",
    arguments: dict | None = None,
    result: dict | None = None,
    kind: str = "text",
    size: int = 4_000,
) -> dict:
    call_id = f"call-{seq}"
    return {
        "seq": seq,
        "assistant": {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": call_id,
                    "function": {
                        "name": tool,
                        "arguments": json.dumps(arguments or {}),
                    },
                }
            ],
        },
        "results": [
            {
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps(
                    result or {"summary": f"result-{seq}", "text": "x" * size}
                ),
            }
        ],
        "context_keys": [],
        "kind": kind,
    }


def _force_compact(tail: ContextTail, *, covered_through: int = 999):
    before = tail_token_count(tail)
    reserve = max(100, min(1_000, before // 2))
    return compact_tail(
        tail,
        fixed_tokens=0,
        input_limit=before + 10,
        reserve_tokens=reserve,
        hot_tail_min_tokens=1,
        hot_tail_max_tokens=max(1, before // 8),
        covered_through=covered_through,
    )


def _receipt(group) -> dict:
    return json.loads(group.assistant["content"])


def test_tail_materializes_complete_pairs_and_execution_references():
    tail = tail_from_state(
        [_group(1)],
        {"call-1": ExecutionRef("execution-1", True)},
    )

    group = tail.groups[0]
    assert group.tool_names == ["read_file"]
    assert group.execution_ids == ["execution-1"]
    assert group.artifact_execution_ids == ["execution-1"]
    assert group.token_count == serialized_tokens([group.assistant, *group.results])
    assert tail_token_count(tail) == group.token_count


@pytest.mark.parametrize("used_ratio", [0.50, 0.60, 0.82])
def test_automatic_compaction_waits_until_thirteen_thousand_tokens_remain(
    used_ratio: float,
):
    tail = tail_from_state([_group(index) for index in range(1, 7)], {})
    input_limit = 100_000
    fixed_tokens = round(input_limit * used_ratio) - tail_token_count(tail)

    result = compact_tail(
        tail,
        fixed_tokens=fixed_tokens,
        input_limit=input_limit,
        reserve_tokens=13_000,
        hot_tail_min_tokens=1_000,
        hot_tail_max_tokens=40_000,
        covered_through=999,
    )

    assert not result.changed
    assert all(group.state == "raw" for group in result.tail.groups)


def test_high_water_compacts_covered_history_once_and_keeps_hot_raw_tail():
    tail = tail_from_state([_group(index, size=12_000) for index in range(1, 13)], {})
    before = tail_token_count(tail)
    input_limit = 100_000

    first = compact_tail(
        tail,
        fixed_tokens=87_000 - before,
        input_limit=input_limit,
        reserve_tokens=13_000,
        hot_tail_min_tokens=1_000,
        hot_tail_max_tokens=4_000,
        covered_through=999,
    )
    second = compact_tail(
        first.tail,
        fixed_tokens=87_000 - before,
        input_limit=input_limit,
        reserve_tokens=13_000,
        hot_tail_min_tokens=1_000,
        hot_tail_max_tokens=4_000,
        covered_through=999,
    )

    assert first.changed
    assert first.reason == "high_water"
    assert any(group.state == "receipt" for group in first.tail.groups)
    assert first.tail.groups[-1].state == "raw"
    assert not second.changed


def test_compaction_never_receipts_groups_beyond_handoff_boundary():
    tail = tail_from_state([_group(index, size=8_000) for index in range(1, 9)], {})

    result = _force_compact(tail, covered_through=2)

    assert any(group.state == "receipt" for group in result.tail.groups[:2])
    assert all(group.state == "raw" for group in result.tail.groups[2:])


def test_receipts_keep_resource_semantics_without_large_payloads():
    before_sha = "a" * 64
    after_sha = "b" * 64
    groups = [
        _group(
            1,
            arguments={"path": "src/main.py", "start_line": 20, "end_line": 40},
            result={
                "summary": "read",
                "start_line": 20,
                "end_line": 40,
                "sha256": after_sha,
                "content": "x" * 12_000,
            },
        ),
        _group(
            2,
            tool="search_code",
            arguments={"query": "run_context", "path": "backend"},
            result={
                "summary": "found",
                "dependency_hash": before_sha,
                "matches": [
                    {"path": "backend/context.py", "line": 42, "text": "x" * 4_000}
                ],
            },
        ),
        _group(
            3,
            tool="edit_file",
            arguments={
                "operation": "replace",
                "path": "src/main.py",
                "sha256": before_sha,
                "old_text": "old",
                "new_text": "x" * 20_000,
            },
            result={
                "summary": "updated",
                "additions": 3,
                "deletions": 2,
                "files": [
                    {
                        "path": "src/main.py",
                        "operation": "replace",
                        "additions": 3,
                        "deletions": 2,
                        "sha256": after_sha,
                        "diff": "x" * 12_000,
                    }
                ],
            },
            kind="file_change",
        ),
        _group(
            4,
            tool="shell",
            arguments={"cwd": "backend", "command": "pytest -q"},
            result={
                "summary": "tests passed",
                "exit_code": 0,
                "stdout": "x" * 12_000,
                "artifact_path": "runs/run-1/tools/call-4.log",
            },
            kind="execution",
        ),
        _group(5, size=1_000),
    ]
    tail = tail_from_state(
        groups,
        {f"call-{index}": ExecutionRef(f"execution-{index}", index == 4) for index in range(1, 6)},
    )

    result = _force_compact(tail, covered_through=4)
    calls = [_receipt(group)["calls"][0] for group in result.tail.groups[:4]]
    serialized = json.dumps(calls)

    assert calls[0]["path"] == "src/main.py"
    assert calls[0]["result"]["start_line"] == 20
    assert calls[0]["result"]["sha256"] == after_sha
    assert calls[1]["query_excerpt"] == "run_context"
    assert calls[1]["result"]["dependency_hash"] == before_sha
    assert calls[1]["result"]["matches"] == [{"path": "backend/context.py", "line": 42}]
    assert calls[2]["result"]["before_sha256"] == before_sha
    assert calls[2]["result"]["after_sha256"] == after_sha
    assert calls[2]["result"]["additions"] == 3
    assert calls[3]["cwd"] == "backend"
    assert calls[3]["command_excerpt"] == "pytest -q"
    assert calls[3]["result"]["exit_code"] == 0
    assert "new_text" not in serialized
    assert "stdout" not in serialized
    assert "diff" not in serialized


def test_covered_failure_becomes_actionable_receipt():
    tail = tail_from_state(
        [
            _group(
                1,
                tool="edit_file",
                arguments={"operation": "replace", "path": "broken.py", "new_text": "x" * 8_000},
                result={
                    "status": "failed",
                    "reason": "old_text did not match",
                    "detail": "x" * 8_000,
                },
                kind="file_change",
            ),
            _group(2),
        ],
        {},
    )

    result = _force_compact(tail, covered_through=1)
    call = _receipt(result.tail.groups[0])["calls"][0]

    assert call["result"]["status"] == "failed"
    assert call["result"]["reason"] == "old_text did not match"
    assert "detail" not in json.dumps(call)


def test_artifact_receipt_exposes_execution_and_artifact_ids():
    tail = tail_from_state(
        [
            _group(
                1,
                result={
                    "summary": "complete output",
                    "artifact_path": "runs/run-1/tools/call-1.json",
                    "text": "x" * 8_000,
                },
            ),
            _group(2),
        ],
        {"call-1": ExecutionRef("execution-1", True)},
    )

    result = _force_compact(tail, covered_through=1)
    call = _receipt(result.tail.groups[0])["calls"][0]

    assert call["execution_id"] == "execution-1"
    assert call["result"]["execution_id"] == "execution-1"
    assert call["result"]["artifact_id"] == "call-1.json"


def test_web_receipts_keep_resource_identity_without_page_body():
    body = "page body " * 2_000
    groups = [
        _group(
            1,
            tool="web_search",
            arguments={"query": "agent context"},
            result={
                "provider": "tavily",
                "result_count": 1,
                "results": [
                    {
                        "title": "Context guide",
                        "url": "https://example.com/context",
                        "domain": "example.com",
                        "snippet": body,
                    }
                ],
            },
        ),
        _group(
            2,
            tool="web_fetch",
            arguments={"url": "https://example.com/context"},
            result={
                "requested_url": "https://example.com/context",
                "final_url": "https://example.com/context",
                "status_code": 200,
                "mime_type": "text/html",
                "title": "Context guide",
                "content_hash": "c" * 64,
                "content": body,
            },
        ),
        _group(3),
    ]
    result = _force_compact(tail_from_state(groups, {}), covered_through=2)
    calls = [_receipt(group)["calls"][0] for group in result.tail.groups[:2]]
    serialized = json.dumps(calls)

    assert calls[0]["result"]["provider"] == "tavily"
    assert calls[0]["result"]["results"][0]["url"] == "https://example.com/context"
    assert calls[1]["url"] == "https://example.com/context"
    assert calls[1]["result"]["content_hash"] == "c" * 64
    assert "page body" not in serialized


def test_tail_round_trip_preserves_non_executable_receipts_and_raw_pairs():
    state = [_group(index) for index in range(1, 4)]
    compacted = _force_compact(tail_from_state(state, {}), covered_through=2).tail
    apply_tail_to_state(compacted, state)
    restored = ContextTail.model_validate_json(compacted.model_dump_json())

    assert restored.model_dump_json() == compacted.model_dump_json()
    assert state[0]["results"] == []
    assert state[-1]["assistant"]["tool_calls"][0]["id"] == state[-1]["results"][0][
        "tool_call_id"
    ]


def test_compaction_preserves_internal_skill_context():
    group = _group(1, size=12_000)
    group["internal_messages"] = [
        {"role": "user", "content": "Skill 正文：" + "规则" * 1_000}
    ]
    compacted = _force_compact(
        tail_from_state([group, _group(2, size=12_000)], {}),
        covered_through=1,
    ).tail

    assert compacted.groups[0].state == "receipt"
    assert compacted.groups[0].internal_messages == group["internal_messages"]
    assert compacted.groups[0].token_count == serialized_tokens(
        [
            compacted.groups[0].assistant,
            *compacted.groups[0].results,
            *compacted.groups[0].internal_messages,
        ]
    )


def test_hard_limit_raises_when_no_covered_group_can_be_compacted():
    tail = tail_from_state([_group(index, size=8_000) for index in range(1, 4)], {})
    before = tail_token_count(tail)

    with pytest.raises(ToolContextExhausted, match="硬上限"):
        compact_tail(
            tail,
            fixed_tokens=0,
            input_limit=before // 2,
            reserve_tokens=100,
            hot_tail_min_tokens=1,
            hot_tail_max_tokens=100,
            covered_through=0,
        )
