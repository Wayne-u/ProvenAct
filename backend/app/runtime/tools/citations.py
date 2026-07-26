from __future__ import annotations

import json
from typing import Any


def citation_key(item: dict[str, Any]) -> str:
    if item.get("source_type") == "code":
        values = (
            "code",
            item.get("workspace_id"),
            item.get("path"),
            item.get("locator"),
            item.get("content_hash"),
        )
    elif item.get("source_type") == "web":
        values = (
            "web",
            item.get("url"),
            item.get("content_hash"),
            item.get("locator"),
        )
    else:
        values = (
            "document",
            item.get("document_id"),
            item.get("chunk_id"),
            item.get("locator") or item.get("page") or item.get("section"),
        )
    return json.dumps(values, ensure_ascii=False, default=str, separators=(",", ":"))


def merge_citations(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        key = citation_key(item)
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return merged
