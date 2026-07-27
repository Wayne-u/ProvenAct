from pathlib import Path

import pytest

from benchmarks.tool_runtime.spec import benchmark_base
from benchmarks.tool_runtime.validation import validate_conflict, validate_normal
from benchmarks.tool_runtime.workspace import prepare_workspaces


def test_benchmark_base_requires_dedicated_directory(tmp_path: Path):
    accepted = tmp_path / "benchmarks" / "tool-runtime"
    assert benchmark_base(str(accepted)) == accepted.resolve()

    with pytest.raises(ValueError, match="benchmarks/tool-runtime"):
        benchmark_base(str(tmp_path / "other"))


def test_workspace_fixtures_are_isolated_git_repositories(tmp_path: Path):
    fixture_root = Path(__file__).parents[1] / "fixtures"
    workspaces = prepare_workspaces(tmp_path, fixture_root)

    assert (workspaces["normal"] / ".git").is_dir()
    assert (workspaces["conflict"] / ".git").is_dir()
    assert "quantity" in (
        workspaces["normal"] / "tests" / "test_inventory.py"
    ).read_text(encoding="utf-8")


def test_validation_requires_concurrency_version_and_conflict(tmp_path: Path, monkeypatch):
    normal = tmp_path / "normal"
    conflict = tmp_path / "conflict"
    (normal / "tests").mkdir(parents=True)
    (conflict).mkdir()
    (normal / "tests" / "test_ok.py").write_text(
        "import unittest\n"
        "class T(unittest.TestCase):\n"
        "    def test_ok(self): self.assertTrue(True)\n",
        encoding="utf-8",
    )
    (conflict / "config.txt").write_text(
        "mode=stable\nrevision=2\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "benchmarks.tool_runtime.validation.subprocess.run",
        lambda command, **_kwargs: type(
            "Result",
            (),
            {
                "returncode": 0,
                "stdout": "7.6.3" if command[0] == "pwsh" else "OK",
                "stderr": "",
            },
        )(),
    )
    events = [
        {
            "id": 1,
            "event_type": "tool_started",
            "tool": {"tool_name": "read_file", "error_code": ""},
        },
        {
            "id": 2,
            "event_type": "tool_started",
            "tool": {"tool_name": "read_file", "error_code": ""},
        },
        {
            "id": 3,
            "event_type": "tool_finished",
            "tool": {"tool_name": "read_file", "error_code": ""},
        },
        {
            "id": 4,
            "event_type": "tool_finished",
            "tool": {"tool_name": "edit_file", "error_code": ""},
        },
    ]
    normal_result = validate_normal(
        normal,
        {"status": "succeeded"},
        events,
        [{"status": "succeeded", "shell_version": "7.6.3"}],
    )
    conflict_result = validate_conflict(
        conflict,
        {"status": "succeeded"},
        [
            {
                "event_type": "tool_finished",
                "tool": {"tool_name": name, "error_code": code},
            }
            for name, code in [
                ("find_files", ""),
                ("read_file", ""),
                ("edit_file", "RESOURCE_CHANGED"),
                ("read_file", ""),
                ("edit_file", ""),
                ("read_file", ""),
            ]
        ],
    )

    assert normal_result["passed"] is True
    assert conflict_result["passed"] is True

    noisy_conflict = validate_conflict(
        conflict,
        {"status": "succeeded"},
        [
            {
                "event_type": "tool_finished",
                "tool": {"tool_name": name, "error_code": code},
            }
            for name, code in [
                ("read_file", ""),
                ("edit_file", "RESOURCE_CHANGED"),
                ("read_file", ""),
                ("edit_file", "GUARD_EVALUATION_FAILED"),
                ("read_file", ""),
            ]
        ],
    )
    assert noisy_conflict["passed"] is False
