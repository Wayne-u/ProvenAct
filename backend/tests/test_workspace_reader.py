from pathlib import Path

from app.runtime.workspace.paths import Workspace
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
    (tmp_path / "main.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    result = WorkspaceReader(Workspace.open(str(tmp_path))).read("main.py", 2, 3)

    assert result["content"] == "two\nthree"
    assert result["citation"]["locator"] == "L2-L3"
    assert len(result["content_hash"]) == 64
