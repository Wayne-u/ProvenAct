import hashlib
import subprocess
from pathlib import Path

import pytest

from app.runtime.workspace.paths import Workspace
from app.runtime.workspace.snapshots import WorkspaceSnapshotStore


def test_snapshot_stores_safe_text_and_only_metadata_for_build_and_binary(tmp_path: Path):
    workspace_root = tmp_path / "project"
    store_root = tmp_path / "stores"
    workspace_root.mkdir()
    (workspace_root / "src").mkdir()
    (workspace_root / "src" / "main.py").write_text("value = 1\n", encoding="utf-8")
    (workspace_root / "asset.bin").write_bytes(b"\x00\x01\x02")
    (workspace_root / "build").mkdir()
    (workspace_root / "build" / "output.txt").write_text("generated", encoding="utf-8")
    (workspace_root / ".env").write_text("TOKEN=secret", encoding="utf-8")
    (workspace_root / "misnamed.txt").write_text(
        "-----BEGIN PRIVATE KEY-----\nsecret",
        encoding="utf-8",
    )
    (workspace_root / ".provenact").mkdir()
    (workspace_root / ".provenact" / "permissions.json").write_text("{}", encoding="utf-8")
    (workspace_root / "node_modules").mkdir()
    (workspace_root / "node_modules" / "package.js").write_text("ignored", encoding="utf-8")

    store = WorkspaceSnapshotStore(Workspace.open(str(workspace_root)), store_root)
    snapshot = store.capture()

    source = snapshot.entries["src/main.py"]
    assert source.kind == "text"
    assert store.read_blob(source.blob_id) == (workspace_root / "src" / "main.py").read_bytes()
    assert snapshot.entries["asset.bin"].kind == "metadata"
    assert snapshot.entries["asset.bin"].sha256 == hashlib.sha256(b"\x00\x01\x02").hexdigest()
    assert snapshot.entries["build/output.txt"].kind == "metadata"
    assert ".env" not in snapshot.entries
    assert "misnamed.txt" not in snapshot.entries
    assert ".provenact/permissions.json" not in snapshot.entries
    assert "node_modules/package.js" not in snapshot.entries
    assert len(snapshot.tree_id) == 40
    verified = subprocess.run(
        ["git", "--git-dir", str(store.store_path), "cat-file", "-t", snapshot.tree_id],
        capture_output=True,
        text=True,
        check=False,
    )
    assert verified.returncode == 0
    assert verified.stdout.strip() == "tree"


def test_snapshot_store_must_be_outside_workspace(tmp_path: Path):
    workspace_root = tmp_path / "project"
    workspace_root.mkdir()
    workspace = Workspace.open(str(workspace_root))

    try:
        WorkspaceSnapshotStore(workspace, workspace_root / ".snapshots")
    except RuntimeError as exc:
        assert "项目目录之外" in str(exc)
    else:
        raise AssertionError("项目内快照对象库应被拒绝")


def test_git_snapshot_includes_tracked_and_unignored_files_only(tmp_path: Path):
    workspace_root = tmp_path / "project"
    workspace_root.mkdir()
    subprocess.run(["git", "init", "--quiet", str(workspace_root)], check=True)
    (workspace_root / ".gitignore").write_text("cache/\n*.log\n", encoding="utf-8")
    (workspace_root / "tracked.txt").write_text("tracked", encoding="utf-8")
    (workspace_root / "untracked.txt").write_text("untracked", encoding="utf-8")
    (workspace_root / "tracked.log").write_text("kept despite ignore", encoding="utf-8")
    (workspace_root / "cache").mkdir()
    (workspace_root / "cache" / "model.bin").write_bytes(b"large runtime data")
    subprocess.run(
        ["git", "-C", str(workspace_root), "add", ".gitignore", "tracked.txt"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(workspace_root), "add", "--force", "tracked.log"],
        check=True,
    )

    snapshot = WorkspaceSnapshotStore(
        Workspace.open(str(workspace_root)),
        tmp_path / "stores",
    ).capture()

    assert set(snapshot.entries) == {
        ".gitignore",
        "tracked.log",
        "tracked.txt",
        "untracked.txt",
    }


def test_snapshot_does_not_follow_directory_links(tmp_path: Path):
    workspace_root = tmp_path / "project"
    outside = tmp_path / "outside"
    workspace_root.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("outside", encoding="utf-8")
    try:
        (workspace_root / "linked").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("当前 Windows 配置不允许创建测试符号链接")

    snapshot = WorkspaceSnapshotStore(
        Workspace.open(str(workspace_root)),
        tmp_path / "stores",
    ).capture()

    assert "linked/secret.txt" not in snapshot.entries
