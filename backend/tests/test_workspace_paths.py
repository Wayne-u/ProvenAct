from pathlib import Path

import pytest

from app.runtime.workspace.paths import Workspace, WorkspacePathError, read_text_file


def test_workspace_rejects_relative_traversal_and_sensitive_files(tmp_path: Path):
    (tmp_path / "source.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
    workspace = Workspace.open(str(tmp_path))

    assert workspace.resolve("source.py", require_file=True) == tmp_path / "source.py"
    with pytest.raises(WorkspacePathError, match="相对路径"):
        workspace.resolve("../outside.txt")
    with pytest.raises(WorkspacePathError, match="敏感路径"):
        workspace.resolve(".env", require_file=True)


def test_workspace_allows_build_directories_but_keeps_vcs_metadata_sensitive(
    tmp_path: Path,
):
    build = tmp_path / "build"
    build.mkdir()
    generated = build / "build.log"
    generated.write_text("configured\n", encoding="utf-8")
    metadata = tmp_path / ".git"
    metadata.mkdir()

    workspace = Workspace.open(str(tmp_path))

    assert workspace.resolve("build", require_file=False) == build
    assert workspace.resolve("build/build.log", require_file=True) == generated
    assert Workspace.is_traversal_excluded("build/build.log") is True
    assert Workspace.is_sensitive("build/build.log") is False
    assert Workspace.is_sensitive(".env.example") is False
    assert Workspace.is_sensitive(".env.sample") is False
    assert Workspace.is_sensitive(".env.template") is False
    assert Workspace.is_sensitive(".env.production") is True
    with pytest.raises(WorkspacePathError, match="敏感路径"):
        workspace.resolve(".git/config")


def test_workspace_rejects_link_escape(tmp_path: Path):
    workspace_root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace_root.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    link = workspace_root / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("当前系统不允许创建测试符号链接")

    with pytest.raises(WorkspacePathError, match="超出工作区"):
        Workspace.open(str(workspace_root)).resolve("linked/secret.txt", require_file=True)


def test_workspace_rejects_a_root_nested_inside_vcs_metadata(tmp_path: Path):
    nested = tmp_path / ".git" / "objects" / "nested"
    nested.mkdir(parents=True)

    with pytest.raises(WorkspacePathError, match="敏感目录"):
        Workspace.open(str(nested))


def test_reopening_a_persisted_workspace_rejects_canonical_drift(tmp_path: Path):
    canonical_root = tmp_path / "workspace"
    replacement = tmp_path / "replacement"
    moved = tmp_path / "moved"
    canonical_root.mkdir()
    replacement.mkdir()
    Workspace.open(str(canonical_root))
    canonical_root.rename(moved)
    try:
        canonical_root.symlink_to(replacement, target_is_directory=True)
    except OSError:
        moved.rename(canonical_root)
        pytest.skip("当前系统不允许创建测试符号链接")

    with pytest.raises(WorkspacePathError, match="canonical"):
        Workspace.reopen(str(canonical_root))


def test_text_reader_rejects_binary_and_large_files(tmp_path: Path):
    binary = tmp_path / "binary.dat"
    binary.write_bytes(b"a\x00b")
    with pytest.raises(WorkspacePathError, match="二进制"):
        read_text_file(binary)

    large = tmp_path / "large.txt"
    large.write_bytes(b"a" * (2 * 1024 * 1024 + 1))
    with pytest.raises(WorkspacePathError, match="2 MiB"):
        read_text_file(large)

    private_key = tmp_path / "custom-name"
    private_key.write_text(
        "-----BEGIN OPENSSH PRIVATE KEY-----\nsecret\n",
        encoding="utf-8",
    )
    with pytest.raises(WorkspacePathError, match="私钥"):
        read_text_file(private_key)
