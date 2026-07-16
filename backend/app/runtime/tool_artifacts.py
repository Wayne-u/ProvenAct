from __future__ import annotations

import copy
import asyncio
import hashlib
import json
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from ..core.config import get_settings
from ..ingestion.chunking import token_count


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


def _log_path(run_id: str, call_id: str) -> Path:
    return (
        get_settings().artifact_dir
        / "runs"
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
        return self.path.relative_to(get_settings().data_dir).as_posix()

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
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)
    return path.relative_to(get_settings().data_dir).as_posix()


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
    root = get_settings().artifact_dir / "runs"
    for run_id in run_ids:
        directory = root / _safe_segment(run_id)
        if directory.parent == root and directory.is_dir():
            shutil.rmtree(directory)


@dataclass
class StagedRunArtifactCleanup:
    run_id: str
    revision: int
    original: Path
    staged: Path | None

    def restore(self) -> None:
        if self.staged is None or not self.staged.exists():
            return
        if self.original.exists():
            raise RuntimeError(f"无法恢复运行产物，目标目录已存在：{self.run_id}")
        os.replace(self.staged, self.original)
        _remove_empty_parent(self.staged.parent)

    def discard(self) -> None:
        if self.staged is not None and self.staged.is_dir():
            shutil.rmtree(self.staged)
            _remove_empty_parent(self.staged.parent)


def _remove_empty_parent(path: Path) -> None:
    try:
        path.rmdir()
    except OSError:
        pass


def stage_run_artifact_cleanup(
    run_id: str,
    revision: int,
) -> StagedRunArtifactCleanup:
    safe_run_id = _safe_segment(run_id)
    if safe_run_id != run_id or revision < 1:
        raise ValueError("运行产物清理标识无效")
    runs_root = get_settings().artifact_dir / "runs"
    original = runs_root / safe_run_id
    if not original.is_dir():
        return StagedRunArtifactCleanup(run_id, revision, original, None)
    cleanup_root = runs_root / ".cleanup"
    cleanup_root.mkdir(parents=True, exist_ok=True)
    staged = cleanup_root / f"{safe_run_id}--{revision}"
    if staged.exists():
        raise RuntimeError(f"运行产物清理暂存目录已存在：{run_id}")
    os.replace(original, staged)
    return StagedRunArtifactCleanup(run_id, revision, original, staged)


def staged_run_artifact_cleanups() -> list[StagedRunArtifactCleanup]:
    runs_root = get_settings().artifact_dir / "runs"
    cleanup_root = runs_root / ".cleanup"
    if not cleanup_root.is_dir():
        return []
    cleanups: list[StagedRunArtifactCleanup] = []
    for staged in cleanup_root.iterdir():
        if not staged.is_dir() or "--" not in staged.name:
            continue
        run_id, raw_revision = staged.name.rsplit("--", 1)
        try:
            revision = int(raw_revision)
        except ValueError:
            continue
        if _safe_segment(run_id) != run_id or revision < 1:
            continue
        cleanups.append(
            StagedRunArtifactCleanup(
                run_id,
                revision,
                runs_root / run_id,
                staged,
            )
        )
    return cleanups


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
    visible = {"summary": summary, **payload}
    if artifact_path:
        visible["artifact_path"] = artifact_path
    return _bounded_json(visible, max_tokens)
