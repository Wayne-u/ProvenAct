from pathlib import Path

import pytest

from app.runtime.workspace.paths import Workspace, WorkspacePathError
from app.runtime.workspace.reader import WorkspaceReader


def test_inspect_and_search_return_relative_code_evidence(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='sample'\n", encoding="utf-8")
    source = tmp_path / "src"
    source.mkdir()
    (source / "service.py").write_text(
        "def answer():\n    return 'needle'\n",
        encoding="utf-8",
    )
    reader = WorkspaceReader(Workspace.open(str(tmp_path)))

    inspection = reader.inspect()
    assert inspection["projects"] == [
        {"path": ".", "type": "python", "manifest": "pyproject.toml"}
    ]
    result = reader.search("needle", ".", regex=False, glob="*.py", max_results=10)
    assert result["matches"][0]["path"] == "src/service.py"
    citation = result["citations"][0]
    assert citation["source_type"] == "code"
    assert citation["path"] == "src/service.py"
    assert citation["locator"] == "L1-L2"
    assert str(tmp_path) not in str(citation)


def test_read_file_limits_line_range_and_hashes_content(tmp_path: Path):
    (tmp_path / "main.py").write_bytes(b"one\ntwo\nthree\n")
    result = WorkspaceReader(Workspace.open(str(tmp_path))).read("main.py", 2, 3)

    assert result["content"] == "two\nthree"
    assert result["citation"]["locator"] == "L2-L3"
    assert len(result["content_hash"]) == 64


def test_read_file_preserves_internal_crlf_for_exact_patch_input(tmp_path: Path):
    source = tmp_path / "main.py"
    source.write_bytes(b"one\r\ntwo\r\nthree\r\n")

    result = WorkspaceReader(Workspace.open(str(tmp_path))).read("main.py", 1, 3)

    assert result["content"] == "one\r\ntwo\r\nthree"
    assert result["citation"]["excerpt"] == result["content"]


def test_build_text_can_be_read_directly_but_is_excluded_from_search(tmp_path: Path):
    build = tmp_path / "build"
    build.mkdir()
    (build / "output.log").write_text("compiler needle\n", encoding="utf-8")
    reader = WorkspaceReader(Workspace.open(str(tmp_path)))

    assert reader.read("build/output.log", 1, None)["content"] == "compiler needle"
    with pytest.raises(WorkspacePathError, match="遍历策略"):
        reader.search("needle", "build", regex=False, glob="*", max_results=10)
    assert reader.search("needle", ".", regex=False, glob="*", max_results=10)[
        "matches"
    ] == []
