from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any

from ..core.config import AGENT_MAX_OUTPUT_TOKENS, get_settings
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
    if not profile.context_window:
        raise ValueError("Chat 模型必须配置 context_window")
    context_window = profile.context_window
    output_tokens = AGENT_MAX_OUTPUT_TOKENS
    safety_tokens = max(
        settings.agent_context_safety_min_tokens,
        math.ceil(context_window * settings.agent_context_safety_ratio),
    )
    input_tokens = context_window - output_tokens - safety_tokens
    if input_tokens <= 0:
        raise ValueError("Chat 模型的上下文窗口不足以容纳输出和安全预算")
    if fixed_tokens < 0:
        raise ValueError("固定上下文预算不能为负数")
    if fixed_tokens > input_tokens:
        raise ValueError("固定上下文超过模型输入上限")
    usable = input_tokens - fixed_tokens
    tool_min_tokens = min(settings.agent_tool_min_tokens, usable) if tools_enabled else 0
    shared_tokens = max(0, usable - tool_min_tokens)
    evidence_tokens = (
        min(
            settings.rag_evidence_budgets[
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


def _tokenizable(value: Any) -> tuple[Any, int]:
    if isinstance(value, list):
        items = []
        image_tokens = 0
        for item in value:
            normalized, count = _tokenizable(item)
            items.append(normalized)
            image_tokens += count
        return items, image_tokens
    if isinstance(value, dict):
        if value.get("type") == "image_url":
            return {"type": "image_url", "image_url": {"url": "[image]"}}, 2048
        items = {}
        image_tokens = 0
        for key, item in value.items():
            normalized, count = _tokenizable(item)
            items[key] = normalized
            image_tokens += count
        return items, image_tokens
    return value, 0


def serialized_tokens(messages: list[dict[str, Any]]) -> int:
    normalized, image_tokens = _tokenizable(messages)
    return token_count(
        json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
    ) + image_tokens
