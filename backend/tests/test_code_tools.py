from pathlib import Path

import pytest

from app.features.tools.code_read import code_read_tools
from app.features.tools.workspace_tools import chat_workspace_tools
from app.runtime.tool_contracts import ToolContext, ToolRegistry
from app.runtime.tool_runtime import ToolRuntime


@pytest.mark.asyncio
async def test_read_file_tool_returns_controlled_model_payload(tmp_path: Path):
    (tmp_path / "main.py").write_text("value = 42\n", encoding="utf-8")
    registry = ToolRegistry(code_read_tools())
    runtime = ToolRuntime(registry)
    prepared = runtime.prepare("read_file", {"path": "main.py"})
    context = ToolContext("run", "kb", [], "profile", "chat", workspace_root=str(tmp_path))

    invoked = await runtime.invoke(context, prepared, artifact_call_id="call")

    assert invoked.result.data["path"] == "main.py"
    assert invoked.result.visible_payload()["evidence"][0]["source_type"] == "code"
    assert str(tmp_path) not in str(invoked.result.visible_payload())


def test_code_registry_is_read_only_and_has_expected_tools():
    specs = code_read_tools()
    assert {spec.name for spec in specs} == {
        "inspect_repository",
        "search_code",
        "read_file",
        "git_diff",
    }
    assert all(spec.effect == "read_only" for spec in specs)
    assert all(spec.capabilities == frozenset({"workspace_read"}) for spec in specs)


def test_chat_workspace_registry_adds_mutation_test_and_command_tools():
    specs = {spec.name: spec for spec in chat_workspace_tools()}

    assert set(specs) == {
        "inspect_repository",
        "search_code",
        "read_file",
        "git_diff",
        "apply_patch",
        "run_tests",
        "execute_command",
    }
    assert specs["apply_patch"].capabilities == frozenset({"workspace_write"})
    assert specs["run_tests"].capabilities == frozenset({"process_execute"})
    assert specs["execute_command"].capabilities == frozenset({"process_execute"})
    assert {
        specs[name].concurrency
        for name in ("apply_patch", "run_tests", "execute_command")
    } == {"workspace"}
