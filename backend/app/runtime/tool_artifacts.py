from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from ..core.config import get_settings
from ..ingestion.chunking import token_count
from .tool_context import ToolGroupKind


def _safe_segment(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", value).strip("._")
    if cleaned and cleaned == value and len(cleaned) <= 120:
        return cleaned
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
    return f"{cleaned[:80] or 'item'}-{digest}"


def _artifact_path(run_id: str, call_id: str) -> Path:
    return (
        get_settings().artifact_dir
        / "runs"
        / _safe_segment(run_id)
        / "tools"
        / f"{_safe_segment(call_id)}.json"
    )


def persist_large_tool_output(
    run_id: str,
    call_id: str,
    payload: dict[str, Any],
    *,
    threshold_tokens: int,
) -> str:
    content = json.dumps(
        payload,
        ensure_ascii=False,
        default=str,
        separators=(",", ":"),
    )
    if token_count(content) <= threshold_tokens:
        return ""
    path = _artifact_path(run_id, call_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)
    return path.relative_to(get_settings().data_dir).as_posix()


def delete_run_artifacts(run_ids: list[str]) -> None:
    root = get_settings().artifact_dir / "runs"
    for run_id in run_ids:
        directory = root / _safe_segment(run_id)
        if directory.parent == root and directory.is_dir():
            shutil.rmtree(directory)


def _text_edges(value: Any, edge_chars: int = 2_000) -> tuple[str, str]:
    text = str(value or "")
    if len(text) <= edge_chars * 2:
        return text, ""
    return text[:edge_chars], text[-edge_chars:]


def _projection(
    payload: dict[str, Any],
    kind: ToolGroupKind,
    summary: str,
    artifact_path: str,
) -> dict[str, Any]:
    projected: dict[str, Any] = {"kind": kind, "summary": summary}
    if artifact_path:
        projected["artifact_path"] = artifact_path
    if kind == "execute":
        for key in ("command", "exit_code", "status", "elapsed_ms"):
            if key in payload:
                projected[key] = payload[key]
        for key in ("stdout", "stderr"):
            head, tail = _text_edges(payload.get(key))
            if head:
                projected[f"{key}_head"] = head
            if tail:
                projected[f"{key}_tail"] = tail
        return projected
    if kind == "write":
        for key in ("path", "target", "size", "bytes", "status"):
            if key in payload:
                projected[key] = payload[key]
        return projected
    if kind == "evidence":
        for key in ("query", "mode", "document_id", "document_name", "evidence"):
            if key in payload:
                projected[key] = payload[key]
        return projected

    for key, value in payload.items():
        if key == "text":
            head, tail = _text_edges(value)
            projected["text_head"] = head
            if tail:
                projected["text_tail"] = tail
        elif key not in {"stdout", "stderr"}:
            projected[key] = value
    return projected


def _bounded_json(payload: dict[str, Any], max_tokens: int) -> str:
    if max_tokens <= 0:
        return ""
    candidate = copy.deepcopy(payload)

    def serialize() -> str:
        return json.dumps(candidate, ensure_ascii=False, default=str, separators=(",", ":"))

    content = serialize()
    while token_count(content) > max_tokens:
        lists = [
            (key, value)
            for key, value in candidate.items()
            if isinstance(value, list) and value
        ]
        if lists:
            max(lists, key=lambda item: len(item[1]))[1].pop()
            candidate["truncated"] = True
            content = serialize()
            continue
        strings = [
            (key, value)
            for key, value in candidate.items()
            if isinstance(value, str)
            and key not in {"kind", "summary", "artifact_path"}
            and len(value) > 80
        ]
        if strings:
            key, value = max(strings, key=lambda item: len(item[1]))
            length = max(80, len(value) // 2)
            candidate[key] = value[-length:] if key.endswith("_tail") else value[:length]
            candidate["truncated"] = True
            content = serialize()
            continue
        minimal = {
            key: candidate[key]
            for key in ("kind", "summary", "artifact_path", "truncated")
            if key in candidate
        }
        content = json.dumps(minimal, ensure_ascii=False, separators=(",", ":"))
        return content if token_count(content) <= max_tokens else ""
    return content


def project_tool_output(
    payload: dict[str, Any],
    *,
    kind: ToolGroupKind,
    summary: str,
    artifact_path: str,
    max_tokens: int,
) -> str:
    return _bounded_json(
        _projection(payload, kind, summary, artifact_path),
        max_tokens,
    )
