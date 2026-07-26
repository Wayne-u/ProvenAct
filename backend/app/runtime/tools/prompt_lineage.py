from __future__ import annotations

import hashlib
import json
from typing import Any

from app.ingestion.chunking import token_count
from app.runtime.context import serialized_tokens, stable_prefix_hash
from app.runtime.tools.state import ToolLoopState


def _hash(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def tool_schema_hash(definitions: list[dict[str, Any]]) -> str:
    return _hash(definitions)


def record_prompt_request(
    state: ToolLoopState,
    messages: list[dict[str, Any]],
    definitions: list[dict[str, Any]],
) -> None:
    schema_hash = tool_schema_hash(definitions)
    if state.tool_schema_hash and state.tool_schema_hash != schema_hash:
        raise RuntimeError("同一 Run 内的工具 Schema 发生变化")
    state.tool_schema_hash = schema_hash
    state.prefix_hash = state.prefix_hash or stable_prefix_hash(
        state.initial_messages,
        definitions,
    )

    if state.lineage_epoch != state.context_epoch:
        state.lineage_epoch = state.context_epoch
        state.lineage_message_count = 0
        state.lineage_prefix_hash = ""
        state.lineage_input_tokens = 0

    if state.lineage_message_count:
        if len(messages) < state.lineage_message_count:
            raise RuntimeError("同一 Context epoch 内的模型消息数量下降")
        preserved = messages[: state.lineage_message_count]
        if _hash(preserved) != state.lineage_prefix_hash:
            raise RuntimeError("同一 Context epoch 内的模型消息前缀被改写")

    current_tokens = serialized_tokens(messages) + token_count(
        json.dumps(definitions, ensure_ascii=False, separators=(",", ":"))
    )
    if current_tokens < state.lineage_input_tokens:
        raise RuntimeError("同一 Context epoch 内的模型输入水位下降")
    state.lineage_message_count = len(messages)
    state.lineage_prefix_hash = _hash(messages)
    state.lineage_input_tokens = current_tokens
