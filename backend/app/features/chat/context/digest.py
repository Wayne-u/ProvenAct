from __future__ import annotations

import hashlib
import json

from .tail import ContextTail


def context_digest(
    *,
    generation_id: str,
    message_seq: int,
    generation_context_json: str,
    tail_json: str,
) -> str:
    payload = json.dumps(
        {
            "generation_id": generation_id,
            "message_seq": message_seq,
            "generation_context": json.loads(generation_context_json),
            "tail": ContextTail.model_validate_json(tail_json).model_dump(mode="json"),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
