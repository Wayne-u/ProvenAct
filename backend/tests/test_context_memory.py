import pytest
from pydantic import ValidationError

from app.runtime.context import serialized_tokens
from app.features.chat.context.memory import (
    HANDOFF_MAX_TOKENS,
    ContextTail,
    RunHandoff,
    RunHandoffDraft,
    TailGroup,
    context_digest,
)


def _group(seq: int = 1) -> TailGroup:
    return TailGroup(
        seq=seq,
        assistant={
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        results=[{"role": "tool", "tool_call_id": "call-1", "content": "ok"}],
        kind="text",
        tool_names=["read_file"],
        token_count=serialized_tokens(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call-1", "content": "ok"},
            ]
        ),
    )


def test_tail_requires_complete_tool_pairs_and_monotonic_sequence():
    tail = ContextTail(groups=[_group(1), _group(2)])
    assert [group.seq for group in tail.groups] == [1, 2]

    invalid = _group().model_dump()
    invalid["results"][0]["tool_call_id"] = "missing"
    with pytest.raises(ValidationError, match="工具调用与结果不完整"):
        TailGroup.model_validate(invalid)
    with pytest.raises(ValidationError, match="严格递增"):
        ContextTail(groups=[_group(2), _group(1)])


def test_handoff_rejects_unknown_fields_and_duplicate_artifacts():
    with pytest.raises(ValidationError):
        RunHandoff.model_validate({"version": 1, "unknown": True})
    with pytest.raises(ValidationError, match="重复 Artifact"):
        RunHandoff(artifact_execution_ids=["execution", "execution"])
    with pytest.raises(ValidationError, match=f"超过 {HANDOFF_MAX_TOKENS}"):
        RunHandoff(current_objective="x" * 60_000)


def test_memory_draft_is_bounded_without_invalidating_existing_handoffs():
    legacy = RunHandoff(
        current_objective="legacy",
        completed=[f"item-{index}" for index in range(25)],
    )
    assert len(legacy.completed) == 25
    with pytest.raises(ValidationError):
        RunHandoffDraft(
            current_objective="current",
            completed=[f"item-{index}" for index in range(25)],
            source_group_seq=1,
        )
    with pytest.raises(ValidationError):
        RunHandoffDraft(
            current_objective="current",
            constraints=["x" * 801],
            source_group_seq=1,
        )


def test_context_digest_is_canonical_and_sensitive_to_boundary():
    tail = ContextTail(groups=[_group()]).model_dump_json()
    handoff = RunHandoff(current_objective="build").model_dump_json()
    first = context_digest(
        generation_id="generation",
        message_seq=2,
        generation_context_json='{"raw_tail":["message"]}',
        tail_json=tail,
        handoff_json=handoff,
    )
    second = context_digest(
        generation_id="generation",
        message_seq=2,
        generation_context_json='{"raw_tail":["message"]}',
        tail_json=tail,
        handoff_json=handoff,
    )
    assert first == second
    assert first != context_digest(
        generation_id="generation",
        message_seq=4,
        generation_context_json='{"raw_tail":["message"]}',
        tail_json=tail,
        handoff_json=handoff,
    )
    assert first != context_digest(
        generation_id="generation",
        message_seq=2,
        generation_context_json='{"raw_tail":["different"]}',
        tail_json=tail,
        handoff_json=handoff,
    )
