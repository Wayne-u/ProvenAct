from __future__ import annotations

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


_PREVIEW_METADATA_KEYS = {
    "summary",
    "status",
    "code",
    "path",
    "operation",
    "sha256",
    "artifact_path",
    "execution_id",
    "trust",
}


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


def tool_working_directory(run_id: str, call_id: str) -> Path:
    path = (
        get_settings().run_artifact_dir
        / _safe_segment(run_id)
        / "work"
        / _safe_segment(call_id)
    )
    path.mkdir(parents=True, exist_ok=False)
    return path


def _binary_path(run_id: str, call_id: str, suffix: str) -> Path:
    if suffix not in {".pdf"}:
        raise ValueError("不支持的工具二进制 Artifact 类型")
    return (
        get_settings().run_artifact_dir
        / _safe_segment(run_id)
        / "tools"
        / f"{_safe_segment(call_id)}{suffix}"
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


def persist_binary_tool_output(
    run_id: str,
    call_id: str,
    content: bytes,
    *,
    suffix: str,
) -> str:
    path = _binary_path(run_id, call_id, suffix)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    if path.stat().st_size != len(content):
        raise RuntimeError("工具二进制 Artifact 写入不完整")
    return path.relative_to(get_settings().context_artifact_dir).as_posix()


def resolve_artifact(storage_key: str) -> Path:
    root = get_settings().context_artifact_dir.resolve()
    path = (root / storage_key).resolve()
    if root not in path.parents:
        raise ValueError("Artifact 存储标识无效")
    return path


def artifact_metadata(
    storage_key: str,
    media_type: str = "application/json",
) -> tuple[str, int, int]:
    path = resolve_artifact(storage_key)
    content = path.read_bytes()
    return (
        hashlib.sha256(content).hexdigest(),
        len(content),
        (
            token_count(content.decode("utf-8"))
            if media_type.startswith("text/") or media_type == "application/json"
            else 0
        ),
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


def artifact_writer(
    threshold_tokens: int,
) -> Callable[[str, str, dict[str, Any], int | None], str]:
    def write(
        run_id: str,
        call_id: str,
        payload: dict[str, Any],
        projection_threshold_tokens: int | None,
    ) -> str:
        return persist_large_tool_output(
            run_id,
            call_id,
            payload,
            threshold_tokens=(
                threshold_tokens
                if projection_threshold_tokens is None
                else min(threshold_tokens, max(0, projection_threshold_tokens))
            ),
        )

    return write


def delete_run_artifacts(run_ids: list[str]) -> None:
    root = get_settings().run_artifact_dir
    for run_id in run_ids:
        directory = root / _safe_segment(run_id)
        if directory.parent == root and directory.is_dir():
            shutil.rmtree(directory)


def _preview_char_count(value: Any, *, key: str = "") -> int:
    if isinstance(value, str):
        return 0 if key in _PREVIEW_METADATA_KEYS else len(value)
    if isinstance(value, dict):
        return sum(
            _preview_char_count(item, key=str(item_key))
            for item_key, item in value.items()
        )
    if isinstance(value, list):
        return sum(_preview_char_count(item, key=key) for item in value)
    return 0


def _bounded_json(
    payload: dict[str, Any],
    max_tokens: int,
    *,
    max_preview_chars: int | None = None,
) -> str:
    if max_tokens <= 0:
        return ""
    content = json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":"))
    if token_count(content) <= max_tokens and (
        max_preview_chars is None
        or _preview_char_count(payload) <= max_preview_chars
    ):
        return content

    scalar_keys = (
        "summary",
        "status",
        "code",
        "retryable",
        "is_error",
        "path",
        "operation",
        "sha256",
        "start_line",
        "end_line",
        "total_lines",
        "next_start_line",
        "offset",
        "next_offset",
        "total_chars",
        "complete",
        "exit_code",
        "cwd",
        "elapsed_ms",
        "timed_out",
        "result_scope",
        "additions",
        "deletions",
        "artifact_path",
        "execution_id",
        "provider",
        "requested_url",
        "final_url",
        "title",
        "mime_type",
        "content_hash",
        "result_count",
        "trust",
    )
    projected = {
        key: payload[key]
        for key in scalar_keys
        if key in payload and not isinstance(payload[key], (dict, list))
    }
    reason = payload.get("reason")
    if isinstance(reason, str):
        projected["reason"] = reason[:2_000]
        if len(reason) > 2_000:
            projected["reason_sha256"] = hashlib.sha256(reason.encode("utf-8")).hexdigest()
    projected["context_projection"] = "artifact" if payload.get("artifact_path") else "bounded"
    projected["truncated"] = True

    def fits(candidate: dict[str, Any]) -> bool:
        return (
            token_count(
                json.dumps(candidate, ensure_ascii=False, default=str, separators=(",", ":"))
            )
            <= max_tokens
            and (
                max_preview_chars is None
                or _preview_char_count(candidate) <= max_preview_chars
            )
        )

    for key, values in payload.items():
        if key == "files" or not isinstance(values, list):
            continue
        selected: list[Any] = []
        projected[key] = selected
        for item in values:
            selected.append(item)
            if not fits(projected):
                selected.pop()
                break
        omitted = len(values) - len(selected)
        if omitted:
            projected[f"{key}_omitted"] = omitted
            if not fits(projected):
                projected.pop(f"{key}_omitted")

    files = payload.get("files")
    if isinstance(files, list):
        projected_files: list[dict[str, Any]] = []
        projected["files"] = projected_files
        for item in files:
            if not isinstance(item, dict):
                continue
            projected_files.append(
                {
                    key: item[key]
                    for key in ("path", "operation", "additions", "deletions", "sha256")
                    if key in item
                }
            )
            if not fits(projected):
                projected_files.pop()
                break
        omitted = len(files) - len(projected_files)
        if omitted:
            projected["files_omitted"] = omitted
            if not fits(projected):
                projected.pop("files_omitted")

    omitted_strings = [
        (key, value)
        for key, value in payload.items()
        if isinstance(value, str)
        and key not in projected
        and key not in {"summary", "reason", "artifact_path", "trust"}
    ]
    string_priority = {
        "stderr_tail": 0,
        "stdout_tail": 1,
        "content": 2,
        "diff": 3,
        "text": 4,
        "command": 5,
    }
    omitted_strings.sort(key=lambda item: string_priority.get(item[0], 6))
    for key, value in omitted_strings:
        low, high, best = 0, len(value), ""
        while low <= high:
            middle = (low + high) // 2
            excerpt = value[-middle:] if key.endswith("_tail") and middle else value[:middle]
            projected[key] = excerpt
            projected[f"{key}_truncated"] = middle < len(value)
            if fits(projected):
                best = excerpt
                low = middle + 1
            else:
                high = middle - 1
        if not best:
            projected.pop(key, None)
            projected.pop(f"{key}_truncated", None)
            continue
        if len(best) < len(value) and key in {"content", "diff"}:
            last_newline = max(best.rfind("\n"), best.rfind("\r"))
            best = best[: last_newline + 1] if last_newline >= 0 else ""
            if not best:
                projected.pop(key, None)
                projected.pop(f"{key}_truncated", None)
                continue
        projected[key] = best
        projected[f"{key}_truncated"] = len(best) < len(value)
        if len(best) < len(value):
            if key == "content" and isinstance(payload.get("start_line"), int):
                while best:
                    projected[key] = best
                    projected_lines = len(best.splitlines())
                    projected["projected_end_line"] = (
                        payload["start_line"] + projected_lines - 1
                    )
                    projected["next_start_line"] = projected["projected_end_line"] + 1
                    if fits(projected):
                        break
                    without_ending = best.rstrip("\r\n")
                    previous_newline = max(
                        without_ending.rfind("\n"),
                        without_ending.rfind("\r"),
                    )
                    best = without_ending[: previous_newline + 1]
                if not best:
                    for field in (
                        key,
                        f"{key}_truncated",
                        "projected_end_line",
                        "next_start_line",
                    ):
                        projected.pop(field, None)
                    continue
            elif key == "content" and isinstance(payload.get("offset"), int):
                projected["next_offset"] = payload["offset"] + len(best)
            projected[f"{key}_sha256"] = hashlib.sha256(value.encode("utf-8")).hexdigest()
            if not fits(projected):
                projected.pop(f"{key}_sha256")

    omitted_fields = sorted(key for key in payload if key not in projected)
    if omitted_fields:
        projected["omitted_fields"] = omitted_fields
        if not fits(projected):
            projected.pop("omitted_fields")
    content = json.dumps(projected, ensure_ascii=False, default=str, separators=(",", ":"))
    if token_count(content) <= max_tokens:
        return content

    minimal = {
        key: projected[key]
        for key in ("summary", "status", "code", "artifact_path", "execution_id", "trust")
        if key in projected
    }
    minimal["context_projection"] = projected["context_projection"]
    minimal["truncated"] = True
    content = json.dumps(minimal, ensure_ascii=False, separators=(",", ":"))
    return content if token_count(content) <= max_tokens else ""


def render_tool_payload(
    payload: dict[str, Any],
    *,
    summary: str,
    artifact_path: str,
    max_tokens: int,
    artifact_preview_chars: int | None = None,
) -> str:
    visible = {"summary": summary, **payload, "trust": "untrusted"}
    if artifact_path:
        visible["artifact_path"] = artifact_path
    return _bounded_json(
        visible,
        max_tokens,
        max_preview_chars=artifact_preview_chars if artifact_path else None,
    )


def render_tool_receipt(content: str, *, execution_id: str = "") -> str:
    try:
        payload = json.loads(content or "{}")
    except json.JSONDecodeError:
        payload = {}
    status = str(payload.get("status") or "")
    exit_code = payload.get("exit_code")
    failed = (
        status in {"failed", "denied"}
        or payload.get("is_error") is True
        or isinstance(exit_code, int)
        and exit_code != 0
    )
    receipt: dict[str, Any] = {
        "receipt": True,
        "summary": str(payload.get("summary") or ("工具调用失败" if failed else "工具结果已消费")),
        "trust": "untrusted",
    }
    if failed:
        receipt["status"] = status or "failed"
        for key in ("code", "retryable", "exit_code", "timed_out"):
            if key in payload:
                receipt[key] = payload[key]
        reason = payload.get("reason")
        if isinstance(reason, str) and reason:
            receipt["reason"] = reason[:2_000]
            if len(reason) > 2_000:
                receipt["reason_sha256"] = hashlib.sha256(reason.encode("utf-8")).hexdigest()
    artifact = str(payload.get("artifact_id") or payload.get("artifact_path") or "")
    if artifact:
        receipt["artifact_id"] = Path(artifact).name
    if execution_id:
        receipt["execution_id"] = execution_id
    return json.dumps(receipt, ensure_ascii=False, separators=(",", ":"))
