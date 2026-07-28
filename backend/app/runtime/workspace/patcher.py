from __future__ import annotations

import asyncio
import difflib
import hashlib
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.runtime.tools.execution_profile import path_write_profile

from .locks import workspace_access_lock
from .mutations import MutationFileState, WorkspaceMutationReceipt
from .paths import Workspace, WorkspacePathError, read_text_file, validate_text_content


@dataclass(frozen=True)
class PatchOperation:
    operation: Literal["replace", "create", "write"]
    path: str
    new_text: str
    old_text: str = ""
    expected_sha256: str = ""


@dataclass(frozen=True)
class PatchFileResult:
    path: str
    operation: str
    diff: str
    additions: int
    deletions: int
    sha256: str
    mutation: WorkspaceMutationReceipt


@dataclass(frozen=True)
class _PreparedChange:
    operation: str
    relative: str
    target: Path
    before: bytes | None
    after: bytes
    mode: int | None
    before_mtime_ns: int | None


def _lf_view(text: str) -> tuple[str, list[int]]:
    normalized: list[str] = []
    raw_offsets = [0]
    index = 0
    while index < len(text):
        if text[index] == "\r":
            index += 2 if index + 1 < len(text) and text[index + 1] == "\n" else 1
            normalized.append("\n")
        else:
            normalized.append(text[index])
            index += 1
        raw_offsets.append(index)
    return "".join(normalized), raw_offsets


def _line_ending(text: str) -> str:
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    cr = text.count("\r") - crlf
    return max((crlf, "\r\n"), (lf, "\n"), (cr, "\r"))[1] if crlf or lf or cr else "\n"


def _replace_text(text: str, old_text: str, new_text: str, path: str) -> str:
    normalized, raw_offsets = _lf_view(text)
    normalized_old = _lf_view(old_text)[0]
    matches = normalized.count(normalized_old) if normalized_old else 0
    if matches != 1:
        raise WorkspacePathError(
            f"old_text 必须恰好匹配一次：{path}（实际 {matches} 次）；"
            "请重新 read_file 目标范围，并从最新内容复制最小唯一片段"
        )
    start = normalized.index(normalized_old)
    raw_start = raw_offsets[start]
    raw_end = raw_offsets[start + len(normalized_old)]
    matched = text[raw_start:raw_end]
    ending = _line_ending(matched if any(char in matched for char in "\r\n") else text)
    replacement = _lf_view(new_text)[0].replace("\n", ending)
    return text[:raw_start] + replacement + text[raw_end:]


def _validated_replacement(before: bytes, text: str) -> bytes:
    return validate_text_content(("\ufeff" if before.startswith(b"\xef\xbb\xbf") else "") + text)


def _target_for_create(workspace: Workspace, relative: str) -> Path:
    normalized = workspace.validate_relative(relative)
    candidate = workspace.root / Path(normalized)
    try:
        parent = candidate.parent.resolve(strict=False)
    except OSError as exc:
        raise WorkspacePathError("创建文件的父目录不存在或不可访问") from exc
    if parent != workspace.root and workspace.root not in parent.parents:
        raise WorkspacePathError("路径超出工作区")
    return parent / candidate.name


def _ensure_create_parent(
    workspace: Workspace,
    operation: PatchOperation,
    created_directories: list[Path],
) -> None:
    parent = _target_for_create(workspace, operation.path).parent
    missing = []
    current = parent
    while current != workspace.root and not current.exists():
        missing.append(current)
        current = current.parent
    if not current.is_dir():
        raise WorkspacePathError("创建文件的父目录不存在或不可访问")
    for directory in reversed(missing):
        try:
            directory.mkdir()
        except OSError as exc:
            raise WorkspacePathError("创建文件的父目录不存在或不可访问") from exc
        created_directories.append(directory)


def _prepare(workspace: Workspace, operation: PatchOperation) -> _PreparedChange:
    if operation.operation == "create":
        target = _target_for_create(workspace, operation.path)
        if target.exists() or target.is_symlink():
            raise WorkspacePathError(f"目标已存在：{operation.path}")
        after = validate_text_content(operation.new_text)
        return _PreparedChange(
            "create",
            workspace.validate_relative(operation.path),
            target,
            None,
            after,
            None,
            None,
        )

    target = workspace.resolve(operation.path, require_file=True)
    text, current_hash = read_text_file(target)
    if not operation.expected_sha256 or current_hash != operation.expected_sha256:
        raise WorkspacePathError(
            f"文件版本已变化：{operation.path}；请重新 read_file 后再修改"
        )
    info = target.stat()
    if operation.operation == "write":
        return _PreparedChange(
            "write",
            workspace.relative(target),
            target,
            target.read_bytes(),
            validate_text_content(operation.new_text),
            stat.S_IMODE(info.st_mode),
            info.st_mtime_ns,
        )
    before = target.read_bytes()
    after = _validated_replacement(
        before,
        _replace_text(text, operation.old_text, operation.new_text, operation.path),
    )
    return _PreparedChange(
        "replace",
        workspace.relative(target),
        target,
        before,
        after,
        stat.S_IMODE(info.st_mode),
        info.st_mtime_ns,
    )


def _write_temp(target: Path, content: bytes, mode: int | None = None) -> Path:
    descriptor, name = tempfile.mkstemp(prefix=".rag-patch-", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        if mode is not None:
            temporary.chmod(mode)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _file_state(
    content: bytes,
    *,
    mtime_ns: int,
    mode: int,
) -> MutationFileState:
    return MutationFileState(
        content,
        hashlib.sha256(content).hexdigest(),
        len(content),
        mtime_ns,
        mode,
    )


def _diff(workspace: Workspace, change: _PreparedChange) -> PatchFileResult:
    before = change.before.decode("utf-8", errors="replace") if change.before else ""
    after = change.after.decode("utf-8")
    lines = list(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile=f"a/{change.relative}",
            tofile=f"b/{change.relative}",
            lineterm="",
        )
    )
    additions = sum(line.startswith("+") and not line.startswith("+++") for line in lines)
    deletions = sum(line.startswith("-") and not line.startswith("---") for line in lines)
    after_info = change.target.stat()
    before = (
        _file_state(
            change.before,
            mtime_ns=change.before_mtime_ns or 0,
            mode=change.mode or 0,
        )
        if change.before is not None
        else None
    )
    after_state = _file_state(
        change.after,
        mtime_ns=after_info.st_mtime_ns,
        mode=stat.S_IMODE(after_info.st_mode),
    )
    return PatchFileResult(
        change.relative,
        change.operation,
        "\n".join(lines),
        additions,
        deletions,
        after_state.sha256,
        WorkspaceMutationReceipt(
            workspace.root,
            change.relative,
            before,
            after_state,
        ),
    )


def _apply_workspace_patch(
    workspace: Workspace,
    operations: list[PatchOperation],
) -> list[PatchFileResult]:
    created_directories: list[Path] = []
    try:
        for operation in operations:
            if operation.operation == "create":
                _ensure_create_parent(workspace, operation, created_directories)
        changes = [_prepare(workspace, operation) for operation in operations]
        temporary: list[Path] = []
        try:
            for change in changes:
                temporary.append(_write_temp(change.target, change.after, change.mode))
        except Exception:
            for staged in temporary:
                staged.unlink(missing_ok=True)
            raise
        committed: list[_PreparedChange] = []
        try:
            for change, staged in zip(changes, temporary, strict=True):
                os.replace(staged, change.target)
                committed.append(change)
        except Exception as exc:
            try:
                for change in reversed(committed):
                    if change.before is None:
                        change.target.unlink(missing_ok=True)
                    else:
                        os.replace(
                            _write_temp(change.target, change.before, change.mode),
                            change.target,
                        )
            except Exception as rollback_error:
                raise RuntimeError("补丁提交和回滚均失败") from rollback_error
            raise WorkspacePathError("补丁提交失败，已回滚本次变更") from exc
        finally:
            for staged in temporary:
                staged.unlink(missing_ok=True)
        return [_diff(workspace, change) for change in changes]
    except Exception:
        for directory in reversed(created_directories):
            try:
                directory.rmdir()
            except OSError:
                pass
        raise


async def apply_workspace_patch(
    workspace: Workspace,
    operations: list[PatchOperation],
) -> list[PatchFileResult]:
    if not operations:
        raise WorkspacePathError("补丁操作不能为空")
    paths = [workspace.validate_relative(item.path) for item in operations]
    if len(paths) != len(set(path.casefold() for path in paths)):
        raise WorkspacePathError("同一补丁不能重复修改同一文件")
    targets = [workspace.root / Path(path) for path in paths]
    lock_paths = list(targets)
    lock_paths.extend(
        target.parent
        for target, operation in zip(targets, operations, strict=True)
        if operation.operation == "create"
    )
    async with workspace_access_lock(
        path_write_profile(workspace.root, *lock_paths)
    ):
        return await asyncio.to_thread(_apply_workspace_patch, workspace, operations)
