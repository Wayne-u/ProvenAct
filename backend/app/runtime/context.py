from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

from ..core.config import get_settings
from ..ingestion.chunking import token_count, truncate_tokens
from ..persistence.models import ModelProfile

INTENT_BUCKETS = {
    "fact": "fact",
    "summary": "standard",
    "procedural": "standard",
    "code": "standard",
    "comparison": "deep",
    "exploratory": "deep",
}


@dataclass(frozen=True)
class ContextLimits:
    context_window: int
    safety_tokens: int
    output_tokens: int
    input_tokens: int
    evidence_tokens: int
    history_tokens: int
    tool_tokens: int


@dataclass(frozen=True)
class PackedContext:
    messages: list[dict[str, Any]]
    token_count: int
    dropped_groups: int


def context_limits(
    profile: ModelProfile,
    intent: str = "fact",
    thinking_effort: str = "off",
    fixed_tokens: int = 0,
) -> ContextLimits:
    settings = get_settings()
    context_window = profile.context_window or 12_000
    bucket = INTENT_BUCKETS.get(intent, "standard")
    requested_output = settings.chat_output_budgets[
        bucket if thinking_effort == "off" else thinking_effort
    ]
    model_output = profile.max_output_tokens or (4_096 if profile.is_local else 16_000)
    output_tokens = min(requested_output, model_output, max(1_000, context_window // 3))
    safety_tokens = max(
        settings.context_safety_min_tokens,
        math.ceil(context_window * settings.context_safety_ratio),
    )
    input_tokens = max(1_000, context_window - output_tokens - safety_tokens)
    usable = max(0, input_tokens - fixed_tokens)
    history_tokens = min(settings.chat_history_budgets[bucket], usable // 4)
    evidence_tokens = min(settings.chat_evidence_budgets[bucket], usable)
    tool_tokens = min(settings.chat_tool_total_max_tokens, int(usable * 0.55))
    return ContextLimits(
        context_window=context_window,
        safety_tokens=safety_tokens,
        output_tokens=output_tokens,
        input_tokens=input_tokens,
        evidence_tokens=evidence_tokens,
        history_tokens=history_tokens,
        tool_tokens=tool_tokens,
    )


def serialized_tokens(messages: list[dict[str, Any]]) -> int:
    return token_count(json.dumps(messages, ensure_ascii=False, separators=(",", ":")))


def _conversation_groups(messages: list[Any]) -> list[list[dict[str, str]]]:
    groups: list[list[dict[str, str]]] = []
    current: list[dict[str, str]] = []
    for item in messages:
        role = item.get("role") if isinstance(item, dict) else item.role
        content = item.get("content") if isinstance(item, dict) else item.content
        status = item.get("status", "succeeded") if isinstance(item, dict) else item.status
        if status != "succeeded" or not content or role not in {"user", "assistant"}:
            continue
        if role == "user" and current:
            groups.append(current)
            current = []
        current.append({"role": role, "content": content})
    if current:
        groups.append(current)
    return groups


def pack_history(messages: list[Any], limit: int) -> PackedContext:
    groups = _conversation_groups(messages)
    selected: list[list[dict[str, str]]] = []
    used = 0
    for group in reversed(groups):
        size = serialized_tokens(group)
        if used + size > limit:
            break
        selected.append(group)
        used += size
    selected.reverse()
    flat = [message for group in selected for message in group]
    if not flat and groups and limit >= 256:
        last = groups[-1]
        per_message = max(128, limit // len(last))
        flat = [
            {**message, "content": truncate_tokens(message["content"], per_message)}
            for message in last
        ]
        used = serialized_tokens(flat)
        return PackedContext(flat, used, len(groups) - 1)
    return PackedContext(flat, used, len(groups) - len(selected))


def tool_message_groups(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    groups: list[list[dict[str, Any]]] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        calls = message.get("tool_calls") or []
        if message.get("role") != "assistant" or not calls:
            groups.append([message])
            index += 1
            continue
        expected = {call.get("id") for call in calls}
        group = [message]
        index += 1
        while index < len(messages) and messages[index].get("role") == "tool":
            group.append(messages[index])
            index += 1
        actual = {item.get("tool_call_id") for item in group[1:]}
        if expected and expected == actual:
            groups.append(group)
    return groups


def pack_tool_history(messages: list[dict[str, Any]], limit: int) -> PackedContext:
    groups = tool_message_groups(messages)
    selected: list[list[dict[str, Any]]] = []
    used = 0
    for group in reversed(groups):
        size = serialized_tokens(group)
        if used + size > limit:
            break
        selected.append(group)
        used += size
    selected.reverse()
    return PackedContext(
        [message for group in selected for message in group],
        used,
        len(groups) - len(selected),
    )
