from pathlib import Path

import pytest

from app.features.tools.code_execution import RunPythonInput, run_python
from app.runtime.tool_contracts import ToolContext, ToolInputError
from app.runtime.workspace.paths import Workspace


@pytest.mark.asyncio
async def test_run_python_executes_workspace_file_with_structured_arguments(
    tmp_path: Path,
):
    script = tmp_path / "show_args.py"
    script.write_text(
        "import json\nimport sys\nprint(json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    workspace = Workspace.open(str(tmp_path))

    result = await run_python(
        workspace,
        ToolContext("run"),
        RunPythonInput(path="show_args.py", args=["alpha", "中文"]),
    )

    assert result.data["status"] == "completed"
    assert result.data["exit_code"] == 0
    assert result.data["stdout"].strip() == '["alpha", "\\u4e2d\\u6587"]'
    assert result.data["stderr"] == ""
    assert str(tmp_path) not in str(result.visible_payload())


@pytest.mark.asyncio
async def test_run_python_rejects_non_python_and_outside_paths(tmp_path: Path):
    (tmp_path / "notes.txt").write_text("not code", encoding="utf-8")
    workspace = Workspace.open(str(tmp_path))

    with pytest.raises(ToolInputError, match=r"\.py"):
        await run_python(
            workspace,
            ToolContext("run"),
            RunPythonInput(path="notes.txt"),
        )

    with pytest.raises(ToolInputError, match="相对路径"):
        await run_python(
            workspace,
            ToolContext("run"),
            RunPythonInput(path=str((tmp_path.parent / "outside.py").resolve())),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("args", "error"),
    [
        (["--token", "secret"], "凭据"),
        ([".env"], "敏感路径"),
        ([".."], "工作区外路径"),
        (["../outside.json"], "工作区外路径"),
    ],
)
async def test_run_python_rejects_unsafe_arguments(
    tmp_path: Path, args: list[str], error: str
):
    (tmp_path / "main.py").write_text("print('ok')\n", encoding="utf-8")

    with pytest.raises(ToolInputError, match=error):
        await run_python(
            Workspace.open(str(tmp_path)),
            ToolContext("run"),
            RunPythonInput(path="main.py", args=args),
        )
