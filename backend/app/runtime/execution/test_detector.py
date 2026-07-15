from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from ..workspace.paths import Workspace, WorkspacePathError, read_text_file


@dataclass(frozen=True)
class TestCandidate:
    candidate_id: str
    runner: str
    path: str
    argv: tuple[str, ...]
    display_argv: tuple[str, ...]
    cwd: Path

    def model_dump(self) -> dict[str, object]:
        return {
            "id": self.candidate_id,
            "runner": self.runner,
            "path": self.path,
            "argv": list(self.display_argv),
        }


def _python_executable(project: Path) -> str:
    candidates = (
        project / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"),
        project / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"),
    )
    return str(next((item for item in candidates if item.is_file()), Path(sys.executable)))


def _npm_candidate(workspace: Workspace, manifest: Path) -> TestCandidate | None:
    try:
        package = json.loads(read_text_file(manifest)[0])
    except (json.JSONDecodeError, WorkspacePathError):
        return None
    command = str(package.get("scripts", {}).get("test", ""))
    if not command or "no test specified" in command.casefold():
        return None
    project = manifest.parent
    relative = workspace.relative(project) or "."
    executable = "npm.cmd" if os.name == "nt" else "npm"
    argv = (executable, "test")
    return TestCandidate(f"npm:{relative}", "npm", relative, argv, argv, project)


def _pytest_candidate(workspace: Workspace, project: Path) -> TestCandidate:
    relative = workspace.relative(project) or "."
    executable = _python_executable(project)
    try:
        displayed_executable = workspace.relative(Path(executable).resolve(strict=True))
    except (OSError, ValueError):
        displayed_executable = "python"
    argv = (executable, "-m", "pytest")
    return TestCandidate(
        f"pytest:{relative}",
        "pytest",
        relative,
        argv,
        (displayed_executable, "-m", "pytest"),
        project,
    )


def _ctest_candidate(workspace: Workspace, project: Path, build: Path) -> TestCandidate:
    relative = workspace.relative(project) or "."
    build_relative = workspace.relative(build)
    test_directory = build.relative_to(project).as_posix()
    argv = ("ctest", "--test-dir", test_directory, "--output-on-failure")
    return TestCandidate(
        f"ctest:{build_relative}",
        "ctest",
        relative,
        argv,
        argv,
        project,
    )


def detect_test_candidates(workspace: Workspace) -> list[TestCandidate]:
    candidates: list[TestCandidate] = []
    for root, directories, files in os.walk(workspace.root, followlinks=False):
        project = Path(root)
        relative = project.relative_to(workspace.root)
        directories[:] = [
            name
            for name in directories
            if len(relative.parts) < 3
            and not Workspace.is_sensitive((relative / name).as_posix())
            and not (project / name).is_symlink()
            and not (project / name).is_junction()
        ]
        names = set(files)
        if "package.json" in names:
            candidate = _npm_candidate(workspace, project / "package.json")
            if candidate:
                candidates.append(candidate)
        pyproject_uses_pytest = False
        if "pyproject.toml" in names:
            try:
                pyproject_uses_pytest = (
                    "[tool.pytest" in read_text_file(project / "pyproject.toml")[0]
                    or (project / "tests").is_dir()
                )
            except WorkspacePathError:
                pass
        if "pytest.ini" in names or pyproject_uses_pytest:
            candidates.append(_pytest_candidate(workspace, project))
        if "CMakeLists.txt" in names:
            for build_name in ("build", "out/build"):
                build = project / build_name
                if (build / "CTestTestfile.cmake").is_file():
                    candidates.append(_ctest_candidate(workspace, project, build))
    return sorted(candidates, key=lambda item: (item.path, item.runner, item.candidate_id))
