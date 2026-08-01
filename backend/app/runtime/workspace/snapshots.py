from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .paths import MAX_TEXT_FILE_BYTES, Workspace, is_link_or_junction
from .git_object_store import GitObjectStore


_VCS_DIRECTORIES = {".git", ".hg", ".svn"}
_IGNORED_DIRECTORIES = {
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "node_modules",
    "venv",
}
_BUILD_DIRECTORIES = {"build", "dist", "target"}
_POLICY_PATH = ".provenact/permissions.json"
_MAX_METADATA_HASH_BYTES = 32 * 1024 * 1024


def workspace_snapshot_id(canonical_root: str) -> str:
    return hashlib.sha256(canonical_root.casefold().encode("utf-8")).hexdigest()[:16]


def delete_workspace_snapshot_store(canonical_root: str, store_root: Path) -> None:
    identifier = workspace_snapshot_id(canonical_root)
    target = store_root / f"{identifier}.git"
    if target.parent == store_root and target.is_dir():
        shutil.rmtree(target)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class SnapshotEntry:
    path: str
    kind: Literal["text", "metadata"]
    sha256: str
    blob_id: str
    size: int
    mtime_ns: int
    mode: int


@dataclass(frozen=True)
class WorkspaceSnapshot:
    tree_id: str
    entries: dict[str, SnapshotEntry]


class WorkspaceSnapshotStore:
    def __init__(self, workspace: Workspace, store_root: Path) -> None:
        resolved_store = store_root.resolve()
        if resolved_store == workspace.root or workspace.root in resolved_store.parents:
            raise RuntimeError("运行快照对象库必须位于项目目录之外")
        self.workspace = workspace
        self.store_path = resolved_store / f"{workspace.workspace_id}.git"
        self.objects = GitObjectStore(self.store_path)

    def _git_worktree(self) -> bool:
        current = self.workspace.root
        while True:
            if (current / ".git").exists():
                return True
            if current.parent == current:
                return False
            current = current.parent

    def _git_files(self) -> list[Path]:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(self.workspace.root),
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
            ],
            check=False,
            capture_output=True,
        )
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"无法读取 Git 工作区文件列表：{detail or result.returncode}")
        return [
            self.workspace.root / Path(os.fsdecode(raw))
            for raw in result.stdout.split(b"\0")
            if raw
        ]

    def _walk_files(self) -> Iterator[Path]:
        def raise_walk_error(error: OSError) -> None:
            raise RuntimeError(f"无法遍历工作区以创建快照：{error}") from error

        for directory, names, files in os.walk(
            self.workspace.root,
            topdown=True,
            followlinks=False,
            onerror=raise_walk_error,
        ):
            current = Path(directory)
            names[:] = [
                name
                for name in names
                if not (
                    name.casefold().startswith(".rag-revert-")
                    or name.casefold() in _VCS_DIRECTORIES
                    or name.casefold() in _IGNORED_DIRECTORIES
                    or Workspace.is_sensitive(self.workspace.relative(current / name))
                    or is_link_or_junction(current / name)
                )
            ]
            yield from (current / name for name in files)

    def capture(self) -> WorkspaceSnapshot:
        entries: dict[str, SnapshotEntry] = {}
        blobs: dict[str, str] = {}
        paths = self._git_files() if self._git_worktree() else self._walk_files()
        for path in paths:
            relative = self.workspace.relative(path)
            if (
                path.name.casefold().startswith(".rag-revert-")
                or relative.casefold() == _POLICY_PATH.casefold()
                or Workspace.is_sensitive(relative)
                or is_link_or_junction(path)
                or not path.is_file()
            ):
                continue
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                continue
            parts = {part.casefold() for part in Path(relative).parts}
            metadata_only = bool(parts & _BUILD_DIRECTORIES)
            content = None
            if not metadata_only and info.st_size <= MAX_TEXT_FILE_BYTES:
                content = path.read_bytes()
                if b"PRIVATE KEY-----" in content[:16_384]:
                    continue
                try:
                    content.decode("utf-8-sig")
                except UnicodeDecodeError:
                    metadata_only = True
                else:
                    metadata_only = b"\x00" in content
            if metadata_only or content is None:
                digest = (
                    _sha256_file(path)
                    if info.st_size <= _MAX_METADATA_HASH_BYTES
                    else ""
                )
                entries[relative] = SnapshotEntry(
                    relative,
                    "metadata",
                    digest,
                    "",
                    info.st_size,
                    info.st_mtime_ns,
                    stat.S_IMODE(info.st_mode),
                )
                continue
            digest = hashlib.sha256(content).hexdigest()
            blob_id = self.objects.write_blob(content)
            entries[relative] = SnapshotEntry(
                relative,
                "text",
                digest,
                blob_id,
                info.st_size,
                info.st_mtime_ns,
                stat.S_IMODE(info.st_mode),
            )
            blobs[relative] = blob_id
        return WorkspaceSnapshot(self.objects.write_tree(blobs), entries)

    def read_blob(self, object_id: str) -> bytes:
        return self.objects.read_blob(object_id)
