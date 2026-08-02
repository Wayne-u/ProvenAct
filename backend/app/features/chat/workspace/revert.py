from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.core.config import get_settings
from app.runtime.workspace.paths import Workspace, is_link_or_junction
from app.runtime.workspace.snapshots import WorkspaceSnapshotStore
from app.features.chat.runs.models import WorkspacePatch


class WorkspaceRevertConflict(RuntimeError):
    def __init__(self, paths: list[str]) -> None:
        super().__init__("工作区文件已发生变化，拒绝覆盖")
        self.paths = paths


@dataclass(frozen=True)
class AggregatedChange:
    path: str
    patches: tuple[WorkspacePatch, ...]

    @property
    def first(self) -> WorkspacePatch:
        return self.patches[0]

    @property
    def last(self) -> WorkspacePatch:
        return self.patches[-1]

    @property
    def revertable(self) -> bool:
        if not self.is_text:
            return False
        return (
            self.first.before_size,
            self.first.before_sha256,
            self.first.before_mode,
        ) != (
            self.last.after_size,
            self.last.after_sha256,
            self.last.after_mode,
        )

    @property
    def is_text(self) -> bool:
        return all(patch.content_kind == "text" for patch in self.patches)

    @property
    def net_changed(self) -> bool:
        before = self.first
        after = self.last
        if before.before_size is None or after.after_size is None:
            return before.before_size is not after.after_size
        identity_before = (
            before.before_size,
            before.before_sha256,
            before.before_mode,
        )
        identity_after = (
            after.after_size,
            after.after_sha256,
            after.after_mode,
        )
        if identity_before != identity_after:
            return True
        return (
            not self.is_text
            and not before.before_sha256
            and not after.after_sha256
            and before.before_mtime_ns != after.after_mtime_ns
        )


def aggregate_workspace_patches(
    patches: list[WorkspacePatch],
) -> list[AggregatedChange]:
    grouped: dict[str, list[WorkspacePatch]] = {}
    for patch in patches:
        grouped.setdefault(patch.path.casefold(), []).append(patch)
    changes = [
        AggregatedChange(items[0].path, tuple(items))
        for items in grouped.values()
    ]
    return [change for change in changes if change.net_changed]


def revertable_change_count(patches: list[WorkspacePatch]) -> int:
    return sum(change.revertable for change in aggregate_workspace_patches(patches))


def workspace_line_changes_by_run(
    store: WorkspaceSnapshotStore,
    changes_by_run: dict[str, list[AggregatedChange]],
) -> dict[str, tuple[int, int]]:
    before_blobs: dict[str, str] = {}
    after_blobs: dict[str, str] = {}
    owners: dict[str, str] = {}
    for index, (run_id, changes) in enumerate(changes_by_run.items()):
        for change in changes:
            if not change.is_text:
                continue
            path = f"{index}/{change.path}"
            owners[path] = run_id
            if change.first.before_size is not None:
                before_blobs[path] = change.first.before_blob_id
            if change.last.after_size is not None:
                after_blobs[path] = change.last.after_blob_id
    totals = {run_id: (0, 0) for run_id in changes_by_run}
    if not owners:
        return totals
    for path, (added, deleted) in store.objects.diff_numstat(
        before_blobs,
        after_blobs,
    ).items():
        run_id = owners[path]
        previous_added, previous_deleted = totals[run_id]
        totals[run_id] = (previous_added + added, previous_deleted + deleted)
    return totals


def _target(workspace: Workspace, relative: str) -> Path:
    normalized = workspace.validate_relative(relative)
    target = workspace.root / Path(normalized)
    current = workspace.root
    for part in Path(normalized).parts[:-1]:
        current /= part
        if current.exists() and is_link_or_junction(current):
            raise WorkspaceRevertConflict([relative])
    return target


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class _RestoreOperation:
    path: str
    target: Path
    content: bytes | None
    mode: int | None
    staged: Path | None = None
    backup: Path | None = None


def _temporary(root: Path, prefix: str) -> Path:
    descriptor, name = tempfile.mkstemp(prefix=prefix, dir=root)
    os.close(descriptor)
    return Path(name)


class WorkspaceReversion:
    def __init__(self, root: Path, operations: list[_RestoreOperation]) -> None:
        self.root = root
        self.operations = operations
        self.created_directories: list[Path] = []

    def apply(self) -> None:
        try:
            for operation in self.operations:
                if operation.content is None:
                    continue
                staged = _temporary(self.root, ".rag-revert-stage-")
                operation.staged = staged
                staged.write_bytes(operation.content)
                if operation.mode is not None:
                    staged.chmod(operation.mode)
        except Exception:
            self.finalize()
            raise
        committed: list[_RestoreOperation] = []
        try:
            for operation in self.operations:
                missing = []
                parent = operation.target.parent
                while parent != parent.parent and not parent.exists():
                    missing.append(parent)
                    parent = parent.parent
                for directory in reversed(missing):
                    directory.mkdir()
                    self.created_directories.append(directory)
                if operation.target.exists():
                    backup = _temporary(self.root, ".rag-revert-backup-")
                    backup.unlink()
                    os.replace(operation.target, backup)
                    operation.backup = backup
                committed.append(operation)
                if operation.staged:
                    os.replace(operation.staged, operation.target)
        except Exception:
            self._rollback(committed)
            raise

    def _rollback(self, committed: list[_RestoreOperation] | None = None) -> None:
        selected = committed if committed is not None else self.operations
        failures: list[OSError] = []
        for operation in reversed(selected):
            try:
                if operation.target.exists():
                    operation.target.unlink()
                if operation.backup and operation.backup.exists():
                    operation.target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(operation.backup, operation.target)
            except OSError as exc:
                failures.append(exc)
        for operation in self.operations:
            if operation.staged:
                operation.staged.unlink(missing_ok=True)
        for directory in reversed(self.created_directories):
            try:
                directory.rmdir()
            except OSError:
                pass
        if failures:
            raise RuntimeError("工作区回退失败且无法完整恢复原状态") from failures[0]

    def rollback(self) -> None:
        self._rollback()

    def finalize(self) -> None:
        for operation in self.operations:
            if operation.backup:
                operation.backup.unlink(missing_ok=True)
            if operation.staged:
                operation.staged.unlink(missing_ok=True)


def prepare_workspace_reversion(
    workspace: Workspace,
    patches: list[WorkspacePatch],
) -> WorkspaceReversion:
    changes = [
        change for change in aggregate_workspace_patches(patches) if change.revertable
    ]
    if not changes:
        raise ValueError("该运行没有可回退的源码改动")
    conflicts = []
    operations = []
    store = WorkspaceSnapshotStore(workspace, get_settings().workspace_snapshot_dir)
    for change in changes:
        target = _target(workspace, change.path)
        final = change.last
        after_exists = final.after_size is not None
        if after_exists:
            if (
                not target.is_file()
                or is_link_or_junction(target)
                or _hash(target) != final.after_sha256
            ):
                conflicts.append(change.path)
                continue
        elif target.exists() or target.is_symlink():
            conflicts.append(change.path)
            continue
        initial = change.first
        before_exists = initial.before_size is not None
        content = store.read_blob(initial.before_blob_id) if before_exists else None
        if before_exists and hashlib.sha256(content).hexdigest() != initial.before_sha256:
            raise RuntimeError(f"Git 快照内容哈希不一致：{change.path}")
        operations.append(
            _RestoreOperation(change.path, target, content, initial.before_mode)
        )
    if conflicts:
        raise WorkspaceRevertConflict(conflicts)
    return WorkspaceReversion(workspace.root, operations)


def prepare_workspace_snapshot_reversion(
    workspace: Workspace,
    tree_id: str,
) -> WorkspaceReversion:
    store = WorkspaceSnapshotStore(workspace, get_settings().workspace_snapshot_dir)
    target_blobs = store.objects.read_tree(tree_id)
    current = store.capture()
    current_blobs = {
        path: entry.blob_id
        for path, entry in current.entries.items()
        if entry.kind == "text"
    }
    operations = []
    for path in sorted(set(current_blobs) | set(target_blobs), key=str.casefold):
        target_blob = target_blobs.get(path)
        if target_blob == current_blobs.get(path):
            continue
        content = store.read_blob(target_blob) if target_blob else None
        operations.append(_RestoreOperation(path, _target(workspace, path), content, None))
    return WorkspaceReversion(workspace.root, operations)
