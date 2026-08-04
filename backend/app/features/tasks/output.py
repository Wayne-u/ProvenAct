from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.runtime.tools.artifacts import resolve_artifact, tool_log_artifact_path


@dataclass(frozen=True)
class OutputSlice:
    content: str
    start: int
    end: int
    total_bytes: int
    omitted_bytes: int = 0


def task_output_path(run_id: str, call_id: str) -> Path:
    return resolve_artifact(tool_log_artifact_path(run_id, call_id))


def _decode_utf8(data: bytes, start: int, end: int, total: int) -> OutputSlice:
    for skipped in range(min(4, len(data) + 1)):
        try:
            return OutputSlice(
                data[skipped:].decode("utf-8"),
                start + skipped,
                end,
                total,
            )
        except UnicodeDecodeError as exc:
            if exc.start != 0:
                return OutputSlice(
                    data[skipped:].decode("utf-8", errors="replace"),
                    start + skipped,
                    end,
                    total,
                )
    raise RuntimeError("后台任务输出不是有效的 UTF-8 文本")


def read_output_window(
    path: Path,
    *,
    before: int | None,
    max_bytes: int,
) -> OutputSlice:
    total = path.stat().st_size
    end = min(before if before is not None else total, total)
    start = max(0, end - max_bytes)
    with path.open("rb") as stream:
        stream.seek(start)
        data = stream.read(end - start)
    return _decode_utf8(data, start, end, total)


def read_output_delta(path: Path, *, cursor: int, max_bytes: int) -> OutputSlice:
    if not path.is_file():
        if cursor:
            raise ValueError("输出游标超过当前任务输出")
        return OutputSlice("", 0, 0, 0)
    total = path.stat().st_size
    if cursor > total:
        raise ValueError("输出游标超过当前任务输出")
    start = max(cursor, total - max_bytes)
    with path.open("rb") as stream:
        stream.seek(start)
        data = stream.read(total - start)
    decoded = _decode_utf8(data, start, total, total)
    return OutputSlice(
        decoded.content,
        decoded.start,
        decoded.end,
        decoded.total_bytes,
        omitted_bytes=max(0, decoded.start - cursor),
    )
