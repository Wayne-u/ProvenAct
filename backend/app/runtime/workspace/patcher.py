from __future__ import annotations

import difflib
import hashlib
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .locks import workspace_lock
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


@dataclass(frozen=True)
class _PreparedChange:
    operation: str
    relative: str
    target: Path
    before: bytes | None
    after: bytes
    mode: int | None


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
            "create", workspace.validate_relative(operation.path), target, None, after, None
        )

    target = workspace.resolve(operation.path, require_file=True)
    text, current_hash = read_text_file(target)
    if not operation.expected_sha256 or current_hash != operation.expected_sha256:
        raise WorkspacePathError(f"文件哈希已变化：{operation.path}")
    if operation.operation == "write":
        return _PreparedChange(
            "write",
            workspace.relative(target),
            target,
            target.read_bytes(),
            validate_text_content(operation.new_text),
            stat.S_IMODE(target.stat().st_mode),
        )
    matches = text.count(operation.old_text)
    if not operation.old_text or matches != 1:
        raise WorkspacePathError(
            f"old_text 必须恰好匹配一次：{operation.path}（实际 {matches} 次）"
        )
    before = target.read_bytes()
    after = validate_text_content(text.replace(operation.old_text, operation.new_text, 1))
    return _PreparedChange(
        "replace",
        workspace.relative(target),
        target,
        before,
        after,
        stat.S_IMODE(target.stat().st_mode),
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


def _diff(change: _PreparedChange) -> PatchFileResult:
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
    return PatchFileResult(
        change.relative,
        change.operation,
        "\n".join(lines),
        additions,
        deletions,
        hashlib.sha256(change.after).hexdigest(),
    )


async def apply_workspace_patch(
    workspace: Workspace,
    operations: list[PatchOperation],
) -> list[PatchFileResult]:
    if not operations:
        raise WorkspacePathError("补丁操作不能为空")
    paths = [workspace.validate_relative(item.path) for item in operations]
    if len(paths) != len(set(path.casefold() for path in paths)):
        raise WorkspacePathError("同一补丁不能重复修改同一文件")

    async with workspace_lock(workspace.root):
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
            return [_diff(change) for change in changes]
        except Exception:
            for directory in reversed(created_directories):
                try:
                    directory.rmdir()
                except OSError:
                    pass
            raise
