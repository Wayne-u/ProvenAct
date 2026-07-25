import hashlib
import os
from pathlib import Path

import pytest

from app.runtime.workspace.patcher import PatchOperation, apply_workspace_patch
from app.runtime.workspace.paths import Workspace, WorkspacePathError
from app.runtime.workspace.reader import WorkspaceReader


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.asyncio
async def test_patch_replaces_and_creates_files_atomically(tmp_path: Path):
    source = tmp_path / "main.py"
    source.write_text("value = 1\n", encoding="utf-8")
    results = await apply_workspace_patch(
        Workspace.open(str(tmp_path)),
        [
            PatchOperation("replace", "main.py", "value = 2", "value = 1", sha256(source)),
            PatchOperation("create", "new.py", "created = True\n"),
        ],
    )

    assert source.read_text(encoding="utf-8") == "value = 2\n"
    assert (tmp_path / "new.py").read_text(encoding="utf-8") == "created = True\n"
    assert [(item.path, item.additions, item.deletions) for item in results] == [
        ("main.py", 1, 1),
        ("new.py", 1, 0),
    ]


@pytest.mark.asyncio
async def test_patch_matches_lf_text_and_preserves_crlf_file(tmp_path: Path):
    source = tmp_path / "main.py"
    source.write_bytes(b"one\r\ntwo\r\nthree\r\n")
    workspace = Workspace.open(str(tmp_path))
    read = WorkspaceReader(workspace).read("main.py", 1, 3)

    await apply_workspace_patch(
        workspace,
        [
            PatchOperation(
                "replace",
                "main.py",
                "one\nchanged\nthree",
                "one\ntwo\nthree",
                read["content_hash"],
            )
        ],
    )

    assert source.read_bytes() == b"one\r\nchanged\r\nthree\r\n"


@pytest.mark.asyncio
async def test_patch_preserves_unmatched_mixed_line_endings_and_utf8_bom(tmp_path: Path):
    source = tmp_path / "main.py"
    source.write_bytes(b"\xef\xbb\xbfone\r\ntwo\nthree\r\n")

    await apply_workspace_patch(
        Workspace.open(str(tmp_path)),
        [
            PatchOperation(
                "replace",
                "main.py",
                "changed\nvalue",
                "two\nthree",
                sha256(source),
            )
        ],
    )

    assert source.read_bytes() == b"\xef\xbb\xbfone\r\nchanged\nvalue\r\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["hash", "match"])
async def test_patch_rejects_hash_conflicts_and_non_unique_matches(
    tmp_path: Path, failure: str
):
    source = tmp_path / "main.py"
    source.write_text("same\nsame\n", encoding="utf-8")
    operation = PatchOperation(
        "replace",
        "main.py",
        "changed",
        "same" if failure == "match" else "same\nsame",
        "0" * 64 if failure == "hash" else sha256(source),
    )

    with pytest.raises(WorkspacePathError):
        await apply_workspace_patch(Workspace.open(str(tmp_path)), [operation])
    assert source.read_text(encoding="utf-8") == "same\nsame\n"


@pytest.mark.asyncio
async def test_patch_rolls_back_committed_files_when_later_commit_fails(
    tmp_path: Path, monkeypatch
):
    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first.write_text("first = 1\n", encoding="utf-8")
    second.write_text("second = 1\n", encoding="utf-8")
    operations = [
        PatchOperation("replace", "first.py", "first = 2", "first = 1", sha256(first)),
        PatchOperation("replace", "second.py", "second = 2", "second = 1", sha256(second)),
    ]
    original_replace = os.replace
    calls = 0

    def fail_second(source, target):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated commit failure")
        return original_replace(source, target)

    monkeypatch.setattr("app.runtime.workspace.patcher.os.replace", fail_second)
    with pytest.raises(WorkspacePathError, match="已回滚"):
        await apply_workspace_patch(Workspace.open(str(tmp_path)), operations)

    assert first.read_text(encoding="utf-8") == "first = 1\n"
    assert second.read_text(encoding="utf-8") == "second = 1\n"
    assert not list(tmp_path.glob(".rag-patch-*"))


@pytest.mark.asyncio
async def test_patch_rejects_duplicate_paths_and_existing_create_target(tmp_path: Path):
    source = tmp_path / "main.py"
    source.write_text("value = 1\n", encoding="utf-8")
    workspace = Workspace.open(str(tmp_path))
    with pytest.raises(WorkspacePathError, match="重复"):
        await apply_workspace_patch(
            workspace,
            [
                PatchOperation("create", "new.py", "one"),
                PatchOperation("create", "NEW.py", "two"),
            ],
        )
    with pytest.raises(WorkspacePathError, match="已存在"):
        await apply_workspace_patch(
            workspace,
            [PatchOperation("create", "main.py", "new")],
        )


@pytest.mark.asyncio
async def test_failed_patch_removes_new_parent_directories(tmp_path: Path):
    source = tmp_path / "main.py"
    source.write_text("value = 1\n", encoding="utf-8")

    with pytest.raises(WorkspacePathError, match="哈希已变化"):
        await apply_workspace_patch(
            Workspace.open(str(tmp_path)),
            [
                PatchOperation("create", "package/nested/new.py", "created = True\n"),
                PatchOperation("replace", "main.py", "value = 2", "value = 1", "0" * 64),
            ],
        )

    assert source.read_text(encoding="utf-8") == "value = 1\n"
    assert not (tmp_path / "package").exists()


@pytest.mark.asyncio
async def test_patch_rejects_sensitive_paths_and_linked_parent_escape(tmp_path: Path):
    workspace_root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace_root.mkdir()
    outside.mkdir()
    workspace = Workspace.open(str(workspace_root))
    with pytest.raises(WorkspacePathError, match="敏感"):
        await apply_workspace_patch(
            workspace,
            [PatchOperation("create", ".env", "TOKEN=secret")],
        )
    link = workspace_root / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("当前系统不允许创建测试符号链接")
    with pytest.raises(WorkspacePathError, match="超出工作区"):
        await apply_workspace_patch(
            workspace,
            [PatchOperation("create", "linked/new.py", "value = 1")],
        )
