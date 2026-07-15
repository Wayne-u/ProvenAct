from __future__ import annotations

import json
from typing import Any, Iterable


def evidence_key(item: dict[str, Any]) -> tuple[str, ...]:
    if item.get("source_type") == "code":
        return (
            "code",
            str(item.get("workspace_id") or ""),
            str(item.get("path") or ""),
            str(item.get("locator") or ""),
            str(item.get("content_hash") or ""),
        )
    return (
        "document",
        str(item.get("document_id") or ""),
        str(item.get("chunk_id") or ""),
        str(item.get("locator") or item.get("page") or item.get("section") or ""),
    )


def deduplicate_evidence(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()
    for item in items:
        key = evidence_key(item)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def collect_step_evidence(steps: list[Any]) -> list[dict[str, Any]]:
    buckets = [list(json.loads(step.evidence_json or "[]")) for step in steps]
    interleaved = [
        bucket[index]
        for index in range(max((len(bucket) for bucket in buckets), default=0))
        for bucket in buckets
        if index < len(bucket)
    ]
    return deduplicate_evidence(interleaved)
