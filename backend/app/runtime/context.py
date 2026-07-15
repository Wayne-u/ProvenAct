from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

from ..core.config import get_settings
from ..ingestion.chunking import token_count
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
    fixed_tokens: int
    shared_tokens: int
    evidence_tokens: int
    history_tokens: int
    tool_tokens: int
    tool_min_tokens: int
    tool_hard_tokens: int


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
    *,
    tools_enabled: bool = True,
) -> ContextLimits:
    settings = get_settings()
    if not profile.context_window or not profile.max_output_tokens:
        raise ValueError("Chat 模型必须配置 context_window 和 max_output_tokens")
    context_window = profile.context_window
    bucket = INTENT_BUCKETS.get(intent, "standard")
    requested_output = settings.chat_output_budgets[
        bucket if thinking_effort == "off" else thinking_effort
    ]
    output_tokens = min(
        requested_output,
        profile.max_output_tokens,
        max(1_000, context_window // 3),
    )
    safety_tokens = max(
        settings.context_safety_min_tokens,
        math.ceil(context_window * settings.context_safety_ratio),
    )
    input_tokens = context_window - output_tokens - safety_tokens
    if input_tokens <= 0:
        raise ValueError("Chat 模型的上下文窗口不足以容纳输出和安全预算")
    usable = max(0, input_tokens - fixed_tokens)
    tool_min_tokens = min(settings.chat_tool_min_tokens, usable) if tools_enabled else 0
    shared_tokens = max(0, usable - tool_min_tokens)
    history_tokens = min(settings.chat_history_soft_max_tokens, int(shared_tokens * 0.35))
    tool_tokens = (
        min(settings.chat_tool_soft_max_tokens, int(shared_tokens * 0.45))
        if tools_enabled
        else 0
    )
    tool_hard_tokens = (
        min(settings.chat_tool_hard_max_tokens, shared_tokens) if tools_enabled else 0
    )
    evidence_tokens = (
        min(settings.chat_evidence_budgets[bucket], tool_hard_tokens)
        if tools_enabled
        else 0
    )
    return ContextLimits(
        context_window=context_window,
        safety_tokens=safety_tokens,
        output_tokens=output_tokens,
        input_tokens=input_tokens,
        fixed_tokens=fixed_tokens,
        shared_tokens=shared_tokens,
        evidence_tokens=evidence_tokens,
        history_tokens=history_tokens,
        tool_tokens=tool_tokens,
        tool_min_tokens=tool_min_tokens,
        tool_hard_tokens=tool_hard_tokens,
    )


def serialized_tokens(messages: list[dict[str, Any]]) -> int:
    return token_count(json.dumps(messages, ensure_ascii=False, separators=(",", ":")))


def _conversation_groups(messages: list[Any]) -> list[list[dict[str, str]]]:
    groups: list[list[dict[str, str]]] = []
    user_message: dict[str, str] | None = None
    for item in messages:
        role = item.get("role") if isinstance(item, dict) else item.role
        content = item.get("content") if isinstance(item, dict) else item.content
        status = item.get("status", "succeeded") if isinstance(item, dict) else item.status
        if status != "succeeded" or not content or role not in {"user", "assistant"}:
            continue
        message = {"role": role, "content": content}
        if role == "user":
            user_message = message
        elif user_message:
            groups.append([user_message, message])
            user_message = None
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
