import json

from app.features.chat.context.digest import context_digest
from app.features.chat.context.tail import ContextTail


def test_checkpoint_digest_covers_generation_message_boundary_and_raw_tail():
    generation = json.dumps(
        {
            "generation": 2,
            "current_state": {"version": 1},
            "rollup": [],
        }
    )
    tail = ContextTail().model_dump_json()
    first = context_digest(
        generation_id="generation-1",
        message_seq=8,
        generation_context_json=generation,
        tail_json=tail,
    )

    assert first == context_digest(
        generation_id="generation-1",
        message_seq=8,
        generation_context_json=generation,
        tail_json=tail,
    )
    assert first != context_digest(
        generation_id="generation-2",
        message_seq=8,
        generation_context_json=generation,
        tail_json=tail,
    )
    assert first != context_digest(
        generation_id="generation-1",
        message_seq=9,
        generation_context_json=generation,
        tail_json=tail,
    )
