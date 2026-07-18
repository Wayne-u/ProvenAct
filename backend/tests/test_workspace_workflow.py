import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app.features.projects.shell_policy import default_shell_policy, policy_hash
from app.features.tools.shell_permission import ShellPermissionPolicy
from app.features.tools.workspace_tools import chat_workspace_tools
from app.runtime.tool_artifacts import delete_run_artifacts
from app.runtime.tool_contracts import ToolContext, ToolRegistry
from app.runtime.tool_loop import run_tool_loop
from app.runtime.tool_runtime import ToolRuntime
from app.runtime.tool_state import ToolActivity, ToolLoopState
from app.runtime.workspace.paths import Workspace


pytestmark = pytest.mark.skipif(
    os.name != "nt" or shutil.which("pwsh") is None,
    reason="PowerShell 7 shell is Windows-only",
)


def _tool_call(call_id: str, name: str, arguments: dict) -> dict:
    return {
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ],
    }


class WorkflowClient:
    def __init__(self, expected_hash: str) -> None:
        self.responses = [
            _tool_call("inspect", "inspect_repository", {"include_git_status": False}),
            _tool_call(
                "search",
                "search_code",
                {"query": "return left - right", "glob": "*.py"},
            ),
            _tool_call("read", "read_file", {"path": "calculator.py"}),
            _tool_call(
                "patch",
                "edit_file",
                {
                    "operations": [
                        {
                            "operation": "replace",
                            "path": "calculator.py",
                            "old_text": "return left - right",
                            "new_text": "return left + right",
                            "expected_sha256": expected_hash,
                        }
                    ]
                },
            ),
            _tool_call("diff", "git_diff", {"scope": "working"}),
            _tool_call("tests", "shell", {"command": "python -m pytest -q"}),
            {"content": "已修正加法并通过测试 [E1]", "tool_calls": []},
        ]

    async def tool_decision_with_usage(self, *_args, **_kwargs):
        return self.responses.pop(0), {"input_tokens": 5, "output_tokens": 2}


class RunCodeClient:
    def __init__(self) -> None:
        source = (
            "import json\nimport sys\n\n\n"
            "def quicksort(values):\n"
            "    if len(values) <= 1:\n"
            "        return values\n"
            "    pivot = values[len(values) // 2]\n"
            "    lower = [value for value in values if value < pivot]\n"
            "    equal = [value for value in values if value == pivot]\n"
            "    upper = [value for value in values if value > pivot]\n"
            "    return quicksort(lower) + equal + quicksort(upper)\n\n\n"
            "values = json.loads(sys.argv[1])\n"
            "print(json.dumps(quicksort(values)))\n"
        )
        self.responses = [
            _tool_call("inspect", "inspect_repository", {"include_git_status": False}),
            _tool_call(
                "patch",
                "edit_file",
                {
                    "operations": [
                        {
                            "operation": "create",
                            "path": "quicksort.py",
                            "old_text": "",
                            "new_text": source,
                            "expected_sha256": "",
                        }
                    ]
                },
            ),
            _tool_call(
                "run",
                "shell",
                {"command": "python quicksort.py '[5, 1, 4, 2, 3]'"},
            ),
            {"content": "运行结果为 [1, 2, 3, 4, 5]", "tool_calls": []},
        ]

    async def tool_decision_with_usage(self, *_args, **_kwargs):
        return self.responses.pop(0), {"input_tokens": 5, "output_tokens": 2}


def _create_project(root: Path) -> str:
    source = "def add(left, right):\n    return left - right\n"
    (root / "calculator.py").write_text(source, encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8"
    )
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_calculator.py").write_text(
        "from calculator import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "baseline",
        ],
        cwd=root,
        check=True,
    )
    return hashlib.sha256((root / "calculator.py").read_bytes()).hexdigest()


@pytest.mark.asyncio
async def test_chat_workspace_tools_complete_reviewed_and_tested_change(tmp_path: Path):
    expected_hash = _create_project(tmp_path)
    workspace = Workspace.open(str(tmp_path))
    policy = default_shell_policy()
    registry = ToolRegistry(chat_workspace_tools(workspace, shell_enabled=True))
    runtime = ToolRuntime(
        registry,
        policy=ShellPermissionPolicy(workspace, policy, policy_hash(policy)),
    )
    client = WorkflowClient(expected_hash)
    context = ToolContext("workflow-run")
    activities: list[tuple[str, str]] = []

    async def observe(activity: ToolActivity) -> None:
        activities.append((activity.phase, activity.tool_name))

    try:
        outcome = await run_tool_loop(
            client,
            ToolLoopState([{"role": "user", "content": "修正并验证加法"}]),
            runtime,
            context,
            max_rounds=8,
            max_tool_calls=8,
            max_output_tokens=1_000,
            max_tool_result_tokens=50_000,
            max_context_tokens=100_000,
            thinking_effort="off",
            observer=observe,
        )
    finally:
        delete_run_artifacts([context.run_id])

    assert outcome.stop_reason == "completed"
    assert outcome.content.startswith("已修正加法")
    assert (tmp_path / "calculator.py").read_text(encoding="utf-8").endswith(
        "return left + right\n"
    )
    finished = [name for phase, name in activities if phase == "finished"]
    assert finished == [
        "inspect_repository",
        "search_code",
        "read_file",
        "edit_file",
        "git_diff",
        "shell",
    ]
    diff_payload = json.loads(outcome.state.groups[-2]["results"][0]["content"])
    test_payload = json.loads(outcome.state.groups[-1]["results"][0]["content"])
    assert "return left + right" in diff_payload["diff"]
    assert test_payload["exit_code"] == 0
    assert "1 passed" in test_payload["stdout_tail"]


@pytest.mark.asyncio
async def test_chat_workspace_runs_new_python_code_without_test_configuration(
    tmp_path: Path,
):
    workspace = Workspace.open(str(tmp_path))
    policy = default_shell_policy()
    registry = ToolRegistry(chat_workspace_tools(workspace, shell_enabled=True))
    runtime = ToolRuntime(
        registry,
        policy=ShellPermissionPolicy(workspace, policy, policy_hash(policy)),
    )
    activities: list[tuple[str, str]] = []

    async def observe(activity: ToolActivity) -> None:
        activities.append((activity.phase, activity.tool_name))

    context = ToolContext("run-code-workflow")
    try:
        outcome = await run_tool_loop(
            RunCodeClient(),
            ToolLoopState([{"role": "user", "content": "写一个排序并运行返回结果"}]),
            runtime,
            context,
            max_rounds=5,
            max_tool_calls=5,
            max_output_tokens=1_000,
            max_tool_result_tokens=50_000,
            max_context_tokens=100_000,
            thinking_effort="off",
            observer=observe,
        )
    finally:
        delete_run_artifacts([context.run_id])

    assert outcome.stop_reason == "completed"
    assert outcome.content == "运行结果为 [1, 2, 3, 4, 5]"
    run_payload = json.loads(outcome.state.groups[-1]["results"][0]["content"])
    assert run_payload["stdout_tail"].strip() == "[1, 2, 3, 4, 5]"
    assert not (tmp_path / "pytest.ini").exists()
    assert [name for phase, name in activities if phase == "finished"] == [
        "inspect_repository",
        "edit_file",
        "shell",
    ]
