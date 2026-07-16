from pathlib import Path

import pytest

from app.features.tools.code_execution import RunTestsInput, run_tests
from app.runtime.execution.test_detector import detect_test_candidates
from app.runtime.tool_contracts import ToolContext
from app.runtime.workspace.paths import Workspace


def context() -> ToolContext:
    return ToolContext("run")


def test_detector_returns_explicit_candidates_for_multiple_runners(tmp_path: Path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text("[project]\nname='sample'\n", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        '{"scripts":{"test":"vitest run"}}', encoding="utf-8"
    )

    candidates = detect_test_candidates(Workspace.open(str(tmp_path)))

    assert [(item.candidate_id, item.runner) for item in candidates] == [
        ("npm:.", "npm"),
        ("pytest:.", "pytest"),
    ]
    assert all(str(tmp_path) not in str(item.model_dump()) for item in candidates)


@pytest.mark.asyncio
async def test_run_tests_requires_selection_for_ambiguous_project(tmp_path: Path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text("[project]\nname='sample'\n", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        '{"scripts":{"test":"vitest run"}}', encoding="utf-8"
    )

    result = await run_tests(
        Workspace.open(str(tmp_path)), context(), RunTestsInput()
    )

    assert result.data["status"] == "selection_required"
    assert len(result.data["candidates"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("passing", [True, False])
async def test_run_tests_returns_structured_pytest_result(tmp_path: Path, passing: bool):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\naddopts='-q'\n",
        encoding="utf-8",
    )
    (tests / "test_sample.py").write_text(
        f"def test_sample():\n    assert {passing!r}\n",
        encoding="utf-8",
    )

    result = await run_tests(
        Workspace.open(str(tmp_path)), context(), RunTestsInput(timeout_seconds=30)
    )

    assert result.data["status"] == "completed"
    assert result.data["exit_code"] == (0 if passing else 1)
    assert result.data["candidate"]["id"] == "pytest:."
