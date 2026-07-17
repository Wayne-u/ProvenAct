from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ...ingestion.chunking import token_count

MEMORY_CATEGORIES = (
    "goals",
    "preferences",
    "constraints",
    "decisions",
    "facts",
    "entities",
    "open_items",
    "outcomes",
)
USER_SOURCED_CATEGORIES = {
    "goals",
    "preferences",
    "constraints",
    "decisions",
    "facts",
}


class MemoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=500)
    source_message_id: str = Field(min_length=1, max_length=36)


class ConversationMemoryV2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[2]
    goals: list[MemoryItem]
    preferences: list[MemoryItem]
    constraints: list[MemoryItem]
    decisions: list[MemoryItem]
    facts: list[MemoryItem]
    entities: list[MemoryItem]
    open_items: list[MemoryItem]
    outcomes: list[MemoryItem] = Field(max_length=8)


def _normalized(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def canonical_memory(memory: ConversationMemoryV2) -> ConversationMemoryV2:
    values = memory.model_dump()
    for category in MEMORY_CATEGORIES:
        values[category] = sorted(
            values[category],
            key=lambda item: (
                item["source_message_id"],
                _normalized(item["text"]),
            ),
        )
    return ConversationMemoryV2.model_validate(values)


def canonical_memory_json(memory: ConversationMemoryV2) -> str:
    return canonical_memory(memory).model_dump_json()


def remove_memory_sources(
    memory: ConversationMemoryV2,
    source_message_ids: set[str],
) -> ConversationMemoryV2:
    values = memory.model_dump()
    for category in MEMORY_CATEGORIES:
        values[category] = [
            item
            for item in values[category]
            if item["source_message_id"] not in source_message_ids
        ]
    return canonical_memory(ConversationMemoryV2.model_validate(values))


def validate_memory(
    memory: ConversationMemoryV2,
    *,
    source_roles: dict[str, str],
    token_limit: int,
) -> ConversationMemoryV2:
    values = memory.model_dump()
    for category in MEMORY_CATEGORIES:
        seen: set[str] = set()
        retained = []
        for item in getattr(memory, category):
            source_id = item.source_message_id
            role = source_roles.get(source_id)
            if role is None:
                raise ValueError("记忆引用了当前会话之外或未成功的消息")
            if category in USER_SOURCED_CATEGORIES and role != "user":
                continue
            if category == "outcomes" and role != "assistant":
                continue
            normalized = _normalized(item.text)
            if normalized in seen:
                raise ValueError(f"记忆分类 {category} 包含重复条目")
            seen.add(normalized)
            retained.append(item.model_dump())
        values[category] = retained

    canonical = canonical_memory(ConversationMemoryV2.model_validate(values))
    content = canonical.model_dump_json()
    if token_count(content) > token_limit:
        raise ValueError("结构化记忆超过 token 上限")
    outcome_content = json.dumps(
        [item.model_dump() for item in canonical.outcomes],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    if token_count(outcome_content) > token_limit // 4:
        raise ValueError("研究成果占用超过记忆预算的 25%")
    return canonical
