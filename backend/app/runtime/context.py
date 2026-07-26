from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any

from ..core.config import get_settings
from ..ingestion.chunking import token_count
from ..persistence.models import ModelProfile

EVIDENCE_INTENT_BUCKETS = {
    "fact": "fact",
    "standard": "standard",
    "deep": "deep",
    "summary": "standard",
    "procedural": "standard",
    "code": "standard",
    "comparison": "deep",
    "exploratory": "deep",
}


def stable_prefix_hash(
    messages: list[dict[str, object]],
    tool_definitions: list[dict],
) -> str:
    system = messages[0] if messages and messages[0].get("role") == "system" else None
    payload = json.dumps(
        {"system": system, "tools": tool_definitions},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ContextLimits:
    context_window: int
    safety_tokens: int
    output_tokens: int
    input_tokens: int
    evidence_tokens: int
    tool_min_tokens: int


def context_limits(
    profile: ModelProfile,
    intent: str | None = None,
    fixed_tokens: int = 0,
    *,
    tools_enabled: bool = True,
) -> ContextLimits:
    settings = get_settings()
    if not profile.context_window or not profile.max_output_tokens:
        raise ValueError("Chat 模型必须配置 context_window 和 max_output_tokens")
    context_window = profile.context_window
    output_tokens = profile.max_output_tokens
    safety_tokens = max(
        settings.context_safety_min_tokens,
        math.ceil(context_window * settings.context_safety_ratio),
    )
    input_tokens = context_window - output_tokens - safety_tokens
    if input_tokens <= 0:
        raise ValueError("Chat 模型的上下文窗口不足以容纳输出和安全预算")
    if fixed_tokens < 0:
        raise ValueError("固定上下文预算不能为负数")
    if fixed_tokens > input_tokens:
        raise ValueError("固定上下文超过模型输入上限")
    usable = input_tokens - fixed_tokens
    tool_min_tokens = min(settings.chat_tool_min_tokens, usable) if tools_enabled else 0
    shared_tokens = max(0, usable - tool_min_tokens)
    evidence_tokens = (
        min(
            settings.chat_evidence_budgets[
                EVIDENCE_INTENT_BUCKETS.get(intent, "standard")
            ],
            shared_tokens,
        )
        if tools_enabled and intent is not None
        else 0
    )
    return ContextLimits(
        context_window=context_window,
        safety_tokens=safety_tokens,
        output_tokens=output_tokens,
        input_tokens=input_tokens,
        evidence_tokens=evidence_tokens,
        tool_min_tokens=tool_min_tokens,
    )


def serialized_tokens(messages: list[dict[str, Any]]) -> int:
    return token_count(json.dumps(messages, ensure_ascii=False, separators=(",", ":")))
