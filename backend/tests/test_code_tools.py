import asyncio
from dataclasses import fields
import hashlib
from pathlib import Path

import pytest

from app.features.tools.code_change import EditFileInput
from app.features.tools.code_read import code_read_tools
from app.features.tools.shell_permission import ShellPermissionPolicy
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.projects.shell_policy import default_shell_policy, policy_hash
from app.runtime.tools.contracts import ToolContext, ToolRegistry
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.workspace.paths import Workspace
from app.runtime.workspace.resources import resource_key


@pytest.mark.asyncio
async def test_read_file_tool_returns_controlled_model_payload(tmp_path: Path):
    (tmp_path / "main.py").write_text("value = 42\n", encoding="utf-8")
    registry = ToolRegistry(code_read_tools(Workspace.open(str(tmp_path))))
    runtime = ToolRuntime(registry)
    prepared = runtime.prepare("read_file", {"path": "main.py"})
    context = ToolContext("run")

    invoked = await runtime.invoke(context, prepared, artifact_call_id="call")

    assert invoked.result.data["path"] == "main.py"
    payload = invoked.result.visible_payload()
    assert payload["evidence"][0]["source_type"] == "code"
    assert "sha256" not in payload
    assert "content_hash" not in payload
    assert len(next(iter(invoked.result.resource_versions.values()))) == 64
    assert invoked.result.context_key.endswith(":main.py:1:1")
    assert str(tmp_path) not in str(payload)


@pytest.mark.asyncio
async def test_same_file_edits_serialize_and_second_version_check_fails(tmp_path: Path):
    target = tmp_path / "shared.txt"
    target.write_text("value = 1\n", encoding="utf-8")
    workspace = Workspace.open(str(tmp_path))
    specs = {
        spec.name: spec
        for spec in chat_workspace_tools(workspace, shell_enabled=False)
    }
    runtime = ToolRuntime(ToolRegistry(list(specs.values())))
    context = ToolContext(
        "run",
        resource_versions={
            resource_key(target): hashlib.sha256(target.read_bytes()).hexdigest()
        },
    )
    calls = [
        runtime.prepare(
            "edit_file",
            {
                "operation": "replace",
                "path": "shared.txt",
                "old_text": "value = 1",
                "new_text": replacement,
            },
        )
        for replacement in ("value = 2", "value = 3")
    ]

    outcomes = await asyncio.gather(
        *[
            runtime.invoke(context, call, artifact_call_id=f"call-{index}")
            for index, call in enumerate(calls)
        ],
        return_exceptions=True,
    )

    failures = [item for item in outcomes if isinstance(item, ToolFailure)]
    assert len(failures) == 1
    assert failures[0].code == "RESOURCE_CHANGED"
    assert target.read_text(encoding="utf-8") in {"value = 2\n", "value = 3\n"}


@pytest.mark.asyncio
async def test_read_file_cache_projects_a_covered_subrange(tmp_path: Path):
    target = tmp_path / "main.py"
    target.write_text("".join(f"line {index}\n" for index in range(1, 31)), encoding="utf-8")
    registry = ToolRegistry(code_read_tools(Workspace.open(str(tmp_path))))
    runtime = ToolRuntime(registry)
    cached = runtime.prepare(
        "read_file",
        {"path": "main.py", "start_line": 1, "line_count": 30},
    )
    requested = runtime.prepare(
        "read_file",
        {"path": "main.py", "start_line": 10, "line_count": 5},
    )
    invoked = await runtime.invoke(ToolContext("run"), cached, artifact_call_id="covered-read")

    projected = cached.spec.cache_resolver(
        cached.parameters,
        invoked,
        requested.parameters,
    )

    assert projected.result.data["content"].splitlines() == [
        f"line {index}" for index in range(10, 15)
    ]
    assert projected.result.data["start_line"] == 10
    assert projected.result.data["end_line"] == 14
    assert projected.result.citations[0]["locator"] == "L10-L14"


@pytest.mark.asyncio
async def test_read_file_cache_combines_adjacent_ranges_with_the_same_hash(tmp_path: Path):
    target = tmp_path / "main.py"
    target.write_text("".join(f"line {index}\n" for index in range(1, 31)), encoding="utf-8")
    registry = ToolRegistry(code_read_tools(Workspace.open(str(tmp_path))))
    runtime = ToolRuntime(registry)
    spec = registry.get("read_file")
    candidates = []
    for start in (1, 11):
        prepared = runtime.prepare(
            "read_file",
            {"path": "main.py", "start_line": start, "line_count": 10},
        )
        invoked = await runtime.invoke(
            ToolContext("run"),
            prepared,
            artifact_call_id=f"range-{start}",
        )
        candidates.append((prepared.parameters, invoked))
    requested = runtime.prepare(
        "read_file",
        {"path": "main.py", "start_line": 8, "line_count": 8},
    )

    projected = spec.cache_aggregator(candidates, requested.parameters)

    assert projected.result.data["content"].splitlines() == [
        f"line {index}" for index in range(8, 16)
    ]
    assert projected.result.citations[0]["locator"] == "L8-L15"


@pytest.mark.asyncio
async def test_workspace_tool_bindings_do_not_cross_roots(tmp_path: Path):
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_root.mkdir()
    second_root.mkdir()
    (first_root / "same.txt").write_text("first", encoding="utf-8")
    (second_root / "same.txt").write_text("second", encoding="utf-8")
    context = ToolContext("run")

    async def read(root: Path):
        runtime = ToolRuntime(ToolRegistry(code_read_tools(Workspace.open(str(root)))))
        prepared = runtime.prepare("read_file", {"path": "same.txt"})
        return await runtime.invoke(context, prepared, artifact_call_id=root.name)

    first = await read(first_root)
    second = await read(second_root)

    assert first.result.data["content"] == "first"
    assert second.result.data["content"] == "second"


def test_tool_context_contains_only_orchestration_identity():
    assert [item.name for item in fields(ToolContext)] == [
        "run_id",
        "call_id",
        "progress_sink",
        "preflight",
        "resource_versions",
        "agent_mode",
    ]


def test_code_registry_is_read_only_and_has_expected_tools(tmp_path: Path):
    specs = code_read_tools(Workspace.open(str(tmp_path)))
    assert {spec.name for spec in specs} == {
        "inspect_repository",
        "find_files",
        "search_code",
        "read_file",
        "git_diff",
    }
    assert all(spec.declared_effect == "read_only" for spec in specs)
    assert all(spec.capabilities == frozenset({"workspace_read"}) for spec in specs)


def test_chat_workspace_registry_adds_edit_and_shell_tools(tmp_path: Path):
    specs = {
        spec.name: spec
        for spec in chat_workspace_tools(
            Workspace.open(str(tmp_path)),
            shell_enabled=True,
        )
    }

    assert set(specs) == {
        "inspect_repository",
        "find_files",
        "search_code",
        "read_file",
        "git_diff",
        "read_tool_output",
        "edit_file",
        "shell",
        "task_status",
        "task_cancel",
    }
    assert specs["edit_file"].capabilities == frozenset({"workspace_write"})
    assert specs["shell"].capabilities == frozenset({"process_execute"})
    edit_profile = specs["edit_file"].resolve_execution(
        specs["edit_file"].validate(
            {"operation": "create", "path": "new.txt", "new_text": "content"}
        )
    )
    assert edit_profile.access == "path_write"
    assert specs["shell"].execution.effect == "mutating"
    assert specs["shell"].execution_resolver is not None


def test_invalid_shell_policy_can_omit_only_shell_tool(tmp_path: Path):
    specs = chat_workspace_tools(
        Workspace.open(str(tmp_path)),
        shell_enabled=False,
    )

    assert {item.name for item in specs} == {
        "inspect_repository",
        "find_files",
        "search_code",
        "read_file",
        "git_diff",
        "read_tool_output",
        "edit_file",
    }


@pytest.mark.asyncio
async def test_search_code_accepts_file_and_directory_with_complete_context_key(
    tmp_path: Path,
):
    (tmp_path / "first.py").write_text("needle = 1\n", encoding="utf-8")
    (tmp_path / "second.txt").write_text("needle = 2\n", encoding="utf-8")
    runtime = ToolRuntime(ToolRegistry(code_read_tools(Workspace.open(str(tmp_path)))))

    file_result = await runtime.invoke(
        ToolContext("run"),
        runtime.prepare(
            "search_code",
            {"query": "needle", "path": "first.py", "glob": "*.cpp"},
        ),
        artifact_call_id="file-search",
    )
    directory_result = await runtime.invoke(
        ToolContext("run"),
        runtime.prepare(
            "search_code",
            {"query": "needle", "path": ".", "glob": "*.py", "max_results": 5},
        ),
        artifact_call_id="directory-search",
    )

    assert [item["path"] for item in file_result.result.data["matches"]] == ["first.py"]
    assert [item["path"] for item in directory_result.result.data["matches"]] == ["first.py"]
    assert file_result.result.context_key != directory_result.result.context_key
    assert len(file_result.result.data["dependency_hash"]) == 64


@pytest.mark.asyncio
async def test_find_files_locates_names_without_reading_contents(tmp_path: Path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_inventory.py").write_text(
        "secret body",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "notes.txt").write_text("notes", encoding="utf-8")
    runtime = ToolRuntime(ToolRegistry(code_read_tools(Workspace.open(str(tmp_path)))))

    result = await runtime.invoke(
        ToolContext("run"),
        runtime.prepare(
            "find_files",
            {"path": "tests", "glob": "*.py", "max_results": 10},
        ),
        artifact_call_id="find-tests",
    )

    assert result.result.data == {
        "paths": ["tests/test_inventory.py"],
        "truncated": False,
    }
    assert ("文件模式", "*.py") in [
        (field.label, field.value) for field in result.parameters
    ]
    assert "secret body" not in str(result.result.visible_payload())


@pytest.mark.asyncio
async def test_edit_file_create_overwrite_and_replace_use_flat_calls(
    tmp_path: Path,
):
    overwrite = tmp_path / "overwrite.py"
    replace = tmp_path / "replace.py"
    overwrite.write_text("old = 1\n", encoding="utf-8")
    replace.write_text("left = 1\nright = 2\n", encoding="utf-8")
    runtime = ToolRuntime(
        ToolRegistry(chat_workspace_tools(Workspace.open(str(tmp_path)), shell_enabled=False))
    )
    versions = {}
    for path in ("overwrite.py", "replace.py"):
        read = await runtime.invoke(
            ToolContext("run"),
            runtime.prepare("read_file", {"path": path}),
            artifact_call_id=f"read-{path}",
        )
        versions.update(read.result.resource_versions)

    calls = [
        {
            "operation": "create",
            "path": "created.py",
            "new_text": "created = True\n",
        },
        {
            "operation": "overwrite",
            "path": "overwrite.py",
            "new_text": "new = 2\n",
        },
        {
            "operation": "replace",
            "path": "replace.py",
            "old_text": "left = 1",
            "new_text": "left = 10",
        },
    ]
    results = []
    for index, call in enumerate(calls):
        results.append(
            await runtime.invoke(
                ToolContext("run", resource_versions=versions),
                runtime.prepare("edit_file", call),
                artifact_call_id=f"edit-{index}",
            )
        )

    assert (tmp_path / "created.py").read_text(encoding="utf-8") == "created = True\n"
    assert overwrite.read_text(encoding="utf-8") == "new = 2\n"
    assert replace.read_text(encoding="utf-8") == "left = 10\nright = 2\n"
    assert [item.result.data["files"][0]["operation"] for item in results] == [
        "create",
        "overwrite",
        "replace",
    ]


@pytest.mark.asyncio
async def test_edit_file_requires_current_runtime_version_to_overwrite(tmp_path: Path):
    target = tmp_path / "module.py"
    target.write_text("value = 1\n", encoding="utf-8")
    runtime = ToolRuntime(
        ToolRegistry(
            chat_workspace_tools(
                Workspace.open(str(tmp_path)),
                shell_enabled=False,
            )
        )
    )

    with pytest.raises(ToolFailure, match="目标已存在"):
        await runtime.invoke(
            ToolContext("run"),
            runtime.prepare(
                "edit_file",
                {
                    "operation": "create",
                    "path": "module.py",
                    "old_text": "",
                    "new_text": "value = 2\n",
                },
            ),
            artifact_call_id="rewrite",
        )
    with pytest.raises(ToolFailure, match="必须先用 read_file") as unread:
        await runtime.invoke(
            ToolContext("run"),
            runtime.prepare(
                "edit_file",
                {
                    "operation": "overwrite",
                    "path": "module.py",
                    "old_text": "",
                    "new_text": "value = 2\n",
                },
            ),
            artifact_call_id="unread-rewrite",
        )
    assert unread.value.code == "RESOURCE_NOT_READ"

    read = await runtime.invoke(
        ToolContext("run"),
        runtime.prepare("read_file", {"path": "module.py"}),
        artifact_call_id="read",
    )
    target.write_text("value = 3\n", encoding="utf-8")
    with pytest.raises(ToolFailure, match="文件版本已变化") as stale:
        await runtime.invoke(
            ToolContext("run", resource_versions=read.result.resource_versions),
            runtime.prepare(
                "edit_file",
                {
                    "operation": "overwrite",
                    "path": "module.py",
                    "new_text": "value = 2\n",
                },
            ),
            artifact_call_id="stale-rewrite",
        )
    assert stale.value.code == "RESOURCE_CHANGED"


@pytest.mark.asyncio
async def test_edit_file_cannot_modify_shell_policy_file(tmp_path: Path):
    runtime = ToolRuntime(
        ToolRegistry(
            chat_workspace_tools(
                Workspace.open(str(tmp_path)),
                shell_enabled=True,
            )
        )
    )
    prepared = runtime.prepare(
        "edit_file",
        {
            "operation": "create",
            "path": ".my-rag/permissions.json",
            "old_text": "",
            "new_text": "{}",
        },
    )

    with pytest.raises(ToolFailure, match="项目设置"):
        await runtime.invoke(ToolContext("run"), prepared, artifact_call_id="call")


def test_edit_file_schema_is_flat_and_explicit():
    schema = EditFileInput.model_json_schema()
    assert "$defs" not in schema
    assert set(schema["required"]) == {
        "operation",
        "path",
        "new_text",
    }
    assert set(schema["properties"]["operation"]["enum"]) == {
        "create",
        "overwrite",
        "replace",
    }
    assert "sha256" not in schema["properties"]
    assert "expected_sha256" not in schema["properties"]
    assert schema["additionalProperties"] is False


@pytest.mark.asyncio
async def test_replace_failure_keeps_original_file(tmp_path: Path):
    source = "left = 1\nright = 2\n"
    target = tmp_path / "module.py"
    target.write_text(source, encoding="utf-8")
    runtime = ToolRuntime(
        ToolRegistry(chat_workspace_tools(Workspace.open(str(tmp_path)), shell_enabled=False))
    )
    read = await runtime.invoke(
        ToolContext("run"),
        runtime.prepare("read_file", {"path": "module.py"}),
        artifact_call_id="read-before-failed-replace",
    )
    prepared = runtime.prepare(
        "edit_file",
        {
            "operation": "replace",
            "path": "module.py",
            "old_text": "missing = 2",
            "new_text": "right = 20",
        },
    )

    with pytest.raises(ToolFailure, match="重新 read_file.*最小唯一片段"):
        await runtime.invoke(
            ToolContext("run", resource_versions=read.result.resource_versions),
            prepared,
            artifact_call_id="failed-replace",
        )
    assert target.read_text(encoding="utf-8") == source


def _approved_workspace_runtime(workspace: Workspace) -> ToolRuntime:
    policy = default_shell_policy()
    return ToolRuntime(
        ToolRegistry(chat_workspace_tools(workspace, shell_enabled=False)),
        policy=ShellPermissionPolicy(workspace, policy, policy_hash(policy)),
    )


@pytest.mark.asyncio
async def test_auto_mode_reads_external_code_and_requests_external_write(tmp_path: Path):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    target = outside / "module.py"
    target.write_text("value = 1\n", encoding="utf-8")
    workspace = Workspace.open(str(root))
    runtime = _approved_workspace_runtime(workspace)

    read = runtime.prepare("read_file", {"path": str(target)})
    read_decision = (
        await runtime.preflight(
            ToolContext("external-code"),
            [("read", read)],
        )
    )["read"]
    read_result = await runtime.invoke(
        ToolContext("external-code"),
        read,
        artifact_call_id="read",
        preflight_context=read_decision.execution_context,
    )
    edit = runtime.prepare(
        "edit_file",
        {
            "operation": "overwrite",
            "path": str(target),
            "old_text": "",
            "new_text": "value = 2\n",
        },
    )
    edit_decision = (
        await runtime.preflight(
            ToolContext("external-code"),
            [("edit", edit)],
        )
    )["edit"]
    edit_result = await runtime.invoke(
        ToolContext(
            "external-code",
            resource_versions=read_result.result.resource_versions,
        ),
        edit,
        artifact_call_id="edit",
        preflight_context=edit_decision.execution_context,
    )

    assert read_decision.action == "allow"
    assert read_result.result.data["path"] == target.resolve().as_posix()
    assert edit_decision.action == "approval"
    assert target.read_text(encoding="utf-8") == "value = 2\n"
    assert edit_result.result.workspace_changes == (target.resolve().as_posix(),)


@pytest.mark.asyncio
async def test_external_code_path_cannot_execute_without_matching_preflight(
    tmp_path: Path,
):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside.py"
    root.mkdir()
    outside.write_text("value = 1\n", encoding="utf-8")
    runtime = _approved_workspace_runtime(Workspace.open(str(root)))
    prepared = runtime.prepare("read_file", {"path": str(outside)})

    with pytest.raises(ToolFailure, match="缺少本次调用的有效审批"):
        await runtime.invoke(
            ToolContext("external-denied"),
            prepared,
            artifact_call_id="read",
        )
