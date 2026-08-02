from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import zlib
from pathlib import Path, PurePosixPath


_OBJECT_ID = re.compile(r"^[0-9a-f]{40}$")
_INITIALIZE_LOCK = threading.Lock()


class GitObjectStore:
    def __init__(self, root: Path) -> None:
        git = shutil.which("git")
        if not git:
            raise RuntimeError("Git 不可用，不能创建运行快照")
        self.git = git
        self.root = root
        with _INITIALIZE_LOCK:
            if not (root / "HEAD").is_file():
                root.parent.mkdir(parents=True, exist_ok=True)
                completed = subprocess.run(
                    [git, "init", "--bare", str(root)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=30,
                    check=False,
                    creationflags=0x08000000 if os.name == "nt" else 0,
                )
                if completed.returncode != 0:
                    detail = completed.stderr.decode("utf-8", errors="replace").strip()
                    raise RuntimeError(f"Git 快照对象库初始化失败：{detail}")
        (root / "objects").mkdir(parents=True, exist_ok=True)

    def _write_object(self, kind: str, content: bytes) -> str:
        raw = f"{kind} {len(content)}\0".encode("ascii") + content
        object_id = hashlib.sha1(raw, usedforsecurity=False).hexdigest()
        destination = self.root / "objects" / object_id[:2] / object_id[2:]
        if destination.is_file():
            return object_id
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=".snapshot-", dir=destination.parent)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(zlib.compress(raw))
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.replace(temporary, destination)
            except FileExistsError:
                temporary.unlink(missing_ok=True)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        return object_id

    def write_blob(self, content: bytes) -> str:
        return self._write_object("blob", content)

    def write_tree(self, blobs: dict[str, str]) -> str:
        root: dict[str, object] = {}
        for relative, object_id in blobs.items():
            if not _OBJECT_ID.fullmatch(object_id):
                raise RuntimeError("快照包含无效 Git blob 标识")
            parts = PurePosixPath(relative).parts
            if not parts or any(part in {"", ".", ".."} for part in parts):
                raise RuntimeError("快照包含无效相对路径")
            node = root
            for part in parts[:-1]:
                child = node.setdefault(part, {})
                if not isinstance(child, dict):
                    raise RuntimeError("快照路径发生文件与目录冲突")
                node = child
            if parts[-1] in node:
                raise RuntimeError("快照包含重复路径")
            node[parts[-1]] = object_id
        return self._write_tree_node(root)

    def diff_numstat(
        self,
        before_blobs: dict[str, str],
        after_blobs: dict[str, str],
    ) -> dict[str, tuple[int, int]]:
        before_tree = self.write_tree(before_blobs)
        after_tree = self.write_tree(after_blobs)
        completed = subprocess.run(
            [
                self.git,
                "--git-dir",
                str(self.root),
                "diff-tree",
                "-r",
                "--no-commit-id",
                "--no-renames",
                "--numstat",
                "-z",
                before_tree,
                after_tree,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        if completed.returncode != 0:
            detail = completed.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"无法统计快照代码行变更：{detail or completed.returncode}")
        changes: dict[str, tuple[int, int]] = {}
        for raw in completed.stdout.split(b"\0"):
            if not raw:
                continue
            try:
                added, deleted, path = raw.split(b"\t", 2)
                changes[path.decode("utf-8")] = (int(added), int(deleted))
            except (UnicodeDecodeError, ValueError) as exc:
                raise RuntimeError("Git 快照行变更统计格式无效") from exc
        return changes

    def _write_tree_node(self, node: dict[str, object]) -> str:
        entries: list[tuple[bytes, bytes]] = []
        for name, value in node.items():
            encoded = name.encode("utf-8")
            if isinstance(value, dict):
                object_id = self._write_tree_node(value)
                content = b"40000 " + encoded + b"\0" + bytes.fromhex(object_id)
                entries.append((encoded + b"/", content))
            else:
                entries.append((encoded, b"100644 " + encoded + b"\0" + bytes.fromhex(value)))
        content = b"".join(entry for _, entry in sorted(entries, key=lambda item: item[0]))
        return self._write_object("tree", content)

    def _read_object(self, object_id: str, expected_kind: bytes) -> bytes:
        if not _OBJECT_ID.fullmatch(object_id):
            raise RuntimeError("Git 快照对象标识无效")
        path = self.root / "objects" / object_id[:2] / object_id[2:]
        try:
            raw = zlib.decompress(path.read_bytes())
            header, content = raw.split(b"\0", 1)
            kind, raw_size = header.split(b" ", 1)
        except (OSError, ValueError, zlib.error) as exc:
            raise RuntimeError("Git 快照对象损坏或缺失") from exc
        if kind != expected_kind or int(raw_size) != len(content):
            raise RuntimeError("Git 快照对象内容无效")
        if hashlib.sha1(raw, usedforsecurity=False).hexdigest() != object_id:
            raise RuntimeError("Git 快照对象哈希校验失败")
        return content

    def read_blob(self, object_id: str) -> bytes:
        return self._read_object(object_id, b"blob")

    def read_tree(self, object_id: str) -> dict[str, str]:
        blobs: dict[str, str] = {}

        def visit(tree_id: str, prefix: tuple[str, ...]) -> None:
            content = self._read_object(tree_id, b"tree")
            offset = 0
            while offset < len(content):
                separator = content.find(b"\0", offset)
                if separator < 0 or separator + 21 > len(content):
                    raise RuntimeError("Git 快照 tree 条目无效")
                try:
                    mode, raw_name = content[offset:separator].split(b" ", 1)
                    name = raw_name.decode("utf-8")
                except (ValueError, UnicodeDecodeError) as exc:
                    raise RuntimeError("Git 快照 tree 路径无效") from exc
                if not name or name in {".", ".."} or "/" in name or "\\" in name:
                    raise RuntimeError("Git 快照 tree 路径无效")
                child_id = content[separator + 1 : separator + 21].hex()
                path = (*prefix, name)
                if mode == b"40000":
                    visit(child_id, path)
                elif mode == b"100644":
                    relative = PurePosixPath(*path).as_posix()
                    if relative in blobs:
                        raise RuntimeError("Git 快照 tree 包含重复路径")
                    blobs[relative] = child_id
                else:
                    raise RuntimeError("Git 快照 tree 包含不支持的模式")
                offset = separator + 21

        visit(object_id, ())
        return blobs
