from __future__ import annotations

import copy
import asyncio
import hashlib
import json
import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO

from app.core.config import get_settings
from app.ingestion.chunking import token_count


def _safe_segment(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", value).strip("._")
    if cleaned and cleaned == value and len(cleaned) <= 120:
        return cleaned
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
    return f"{cleaned[:80] or 'item'}-{digest}"


def _artifact_path(run_id: str, call_id: str) -> Path:
    return (
        get_settings().run_artifact_dir
        / _safe_segment(run_id)
        / "tools"
        / f"{_safe_segment(call_id)}.json"
    )


def _log_path(run_id: str, call_id: str) -> Path:
    return (
        get_settings().run_artifact_dir
        / _safe_segment(run_id)
        / "tools"
        / f"{_safe_segment(call_id)}.log"
    )


class RunToolLog:
    def __init__(self, run_id: str, call_id: str) -> None:
        self.path = _log_path(run_id, call_id)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._stream: BinaryIO = self.path.open("xb")
        self._lock = asyncio.Lock()
        self._last_channel = ""

    @property
    def artifact_path(self) -> str:
        return self.path.relative_to(get_settings().context_artifact_dir).as_posix()

    async def write(self, channel: str, chunk: bytes) -> None:
        if channel not in {"stdout", "stderr"}:
            raise ValueError("未知的命令输出通道")
        if not chunk:
            return
        async with self._lock:
            if channel != self._last_channel:
                self._stream.write(f"\n--- {channel} ---\n".encode("ascii"))
                self._last_channel = channel
            self._stream.write(chunk)
            self._stream.flush()

    def close(self) -> None:
        if self._stream.closed:
            return
        self._stream.flush()
        os.fsync(self._stream.fileno())
        self._stream.close()

    def __enter__(self) -> "RunToolLog":
        return self

    def __exit__(self, _type, _value, _traceback) -> None:
        self.close()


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
    encoded = content.encode("utf-8")
    try:
        with temporary.open("wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    if path.stat().st_size != len(encoded):
        raise RuntimeError("工具输出 Artifact 写入不完整")
    return path.relative_to(get_settings().context_artifact_dir).as_posix()


def resolve_artifact(storage_key: str) -> Path:
    root = get_settings().context_artifact_dir.resolve()
    path = (root / storage_key).resolve()
    if root not in path.parents:
        raise ValueError("Artifact 存储标识无效")
    return path


def artifact_metadata(storage_key: str) -> tuple[str, int, int]:
    path = resolve_artifact(storage_key)
    content = path.read_bytes()
    return (
        hashlib.sha256(content).hexdigest(),
        len(content),
        token_count(content.decode("utf-8", errors="replace")),
    )


def cloned_artifact_storage_key(storage_key: str, target_run_id: str) -> str:
    source = resolve_artifact(storage_key)
    target = (
        get_settings().run_artifact_dir
        / _safe_segment(target_run_id)
        / "tools"
        / _safe_segment(source.name)
    )
    return target.relative_to(get_settings().context_artifact_dir).as_posix()


def clone_artifact(storage_key: str, target_run_id: str) -> str:
    source = resolve_artifact(storage_key)
    if not source.is_file():
        raise FileNotFoundError("源 Artifact 不存在")
    target_key = cloned_artifact_storage_key(storage_key, target_run_id)
    target = resolve_artifact(target_key)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    if target.exists() or temporary.exists():
        raise FileExistsError("Fork Artifact 目标已存在")
    try:
        with source.open("rb") as reader, temporary.open("xb") as writer:
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, target)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return target_key


def artifact_writer(threshold_tokens: int) -> Callable[[str, str, dict[str, Any]], str]:
    def write(run_id: str, call_id: str, payload: dict[str, Any]) -> str:
        return persist_large_tool_output(
            run_id,
            call_id,
            payload,
            threshold_tokens=threshold_tokens,
        )

    return write


def delete_run_artifacts(run_ids: list[str]) -> None:
    root = get_settings().run_artifact_dir
    for run_id in run_ids:
        directory = root / _safe_segment(run_id)
        if directory.parent == root and directory.is_dir():
            shutil.rmtree(directory)


def _bounded_json(payload: dict[str, Any], max_tokens: int) -> str:
    if max_tokens <= 0:
        return ""
    candidate = copy.deepcopy(payload)

    def serialize() -> str:
        return json.dumps(candidate, ensure_ascii=False, default=str, separators=(",", ":"))

    content = serialize()
    while token_count(content) > max_tokens:
        lists = [
            (key, value) for key, value in candidate.items() if isinstance(value, list) and value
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
            and key not in {"summary", "artifact_path"}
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
            for key in ("summary", "artifact_path", "truncated")
            if key in candidate
        }
        content = json.dumps(minimal, ensure_ascii=False, separators=(",", ":"))
        return content if token_count(content) <= max_tokens else ""
    return content


def render_tool_payload(
    payload: dict[str, Any],
    *,
    summary: str,
    artifact_path: str,
    max_tokens: int,
) -> str:
    visible = {"summary": summary, **payload, "trust": "untrusted"}
    if artifact_path:
        visible["artifact_path"] = artifact_path
    return _bounded_json(visible, max_tokens)


def render_tool_receipt(content: str, *, execution_id: str = "") -> str:
    try:
        payload = json.loads(content or "{}")
    except json.JSONDecodeError:
        payload = {}
    receipt = {
        "receipt": True,
        "summary": str(payload.get("summary") or "工具结果已消费"),
        "trust": "untrusted",
    }
    artifact = str(payload.get("artifact_id") or payload.get("artifact_path") or "")
    if artifact:
        receipt["artifact_id"] = Path(artifact).name
    if execution_id:
        receipt["execution_id"] = execution_id
    return json.dumps(receipt, ensure_ascii=False, separators=(",", ":"))
