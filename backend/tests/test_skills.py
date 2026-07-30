from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.features.skills.install import (
    SkillInstallError,
    install_skill_from_workspace,
)
from app.features.skills.loader import (
    BUNDLED_SKILL_NAMES,
    load_bundled_skills,
    load_effective_skills,
    load_skill_root,
)
from app.features.skills.policy import (
    SkillToolGuard,
    skill_preapproved_tools,
    skill_tool_allowlist,
)
from app.features.skills.matching import path_matches, referenced_paths, unique_path_skill
from app.features.skills.runtime import (
    SkillActivation,
    SkillCatalogSnapshot,
    SkillSnapshot,
    activation_context_message,
    catalog_system_message,
)
from app.features.skills.storage import SkillContentBlob
from app.features.projects.models import ProjectDisabledSkill
from app.features.projects.shell_policy import default_shell_policy, policy_hash
from app.ingestion.chunking import token_count
from app.features.skills.tools import InstallSkillInput, skill_tools
from app.features.chat.runs.models import ConversationRun
from app.features.chat.runs.skill_transition import skill_after_tool
from app.main import app
from app.persistence.database import SessionLocal
from app.persistence.models import utcnow
from app.runtime.tools.contracts import (
    InvokedTool,
    ToolContext,
    ToolRegistry,
    ToolResult,
)
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.loop import run_tool_loop
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.artifacts import delete_run_artifacts
from app.runtime.tools.state import ToolLoopState
from app.runtime.workspace.paths import Workspace
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.tools.shell import shell_tool
from app.features.tools.shell_permission import ShellPermissionPolicy
from tests.api_client import authenticate, create_project, post_run


def _write_skill(
    root: Path,
    name: str,
    *,
    description: str = "检查代码",
    extra: str = "",
    body: str = "按顺序检查当前代码。",
) -> Path:
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "SKILL.md"
    path.write_text(
        f"---\nname: {name}\ndescription: {description}\n{extra}---\n\n{body}\n",
        encoding="utf-8",
    )
    return path


def test_skill_loader_uses_project_over_user_without_fallback(tmp_path: Path):
    user_root = tmp_path / "user-skills"
    project_root = tmp_path / "project"
    _write_skill(user_root, "review", description="用户版本")
    project_path = _write_skill(
        project_root / ".claude" / "skills",
        "review",
        description="项目版本",
    )
    _write_skill(user_root, "shared", description="共享 Skill")

    records = load_effective_skills(project_root, user_root)

    assert set(records) == {"review", "shared", *BUNDLED_SKILL_NAMES}
    assert records["review"].source == "project"
    assert records["review"].description == "项目版本"
    assert records["review"].shadowed_source == "user"
    assert records["shared"].source == "user"
    assert all(records[name].source == "system" for name in BUNDLED_SKILL_NAMES)

    project_path.write_text("---\nname: wrong\n---\nbody\n", encoding="utf-8")
    records = load_effective_skills(project_root, user_root)
    assert records["review"].source == "project"
    assert records["review"].valid is False
    assert records["review"].shadowed_source == "user"


def test_skill_loader_rejects_invalid_and_oversized_files(tmp_path: Path):
    project_root = tmp_path / "project"
    skill_root = project_root / ".claude" / "skills"
    _write_skill(skill_root, "valid", extra="allowed-tools: [read_file, search_code]\n")
    _write_skill(skill_root, "unknown", extra="hooks: {}\n")
    _write_skill(skill_root, "escaped", extra="paths: [../secrets/**]\n")
    _write_skill(skill_root, "mismatch", extra="", body="内容")
    mismatch = skill_root / "mismatch" / "SKILL.md"
    mismatch.write_text("---\nname: another\ndescription: 不匹配\n---\n正文\n", encoding="utf-8")
    oversized = _write_skill(skill_root, "oversized")
    oversized.write_bytes(oversized.read_bytes() + b"x" * (64 * 1024))

    records = load_effective_skills(project_root, tmp_path / "missing-user")

    assert records["valid"].valid is True
    assert records["valid"].allowed_tools == ("read_file", "search_code")
    assert records["unknown"].valid is False
    assert "Extra inputs" in records["unknown"].errors[0]
    assert records["unknown"].root == skill_root / "unknown"
    assert records["escaped"].valid is False
    assert "相对模式" in records["escaped"].errors[0]
    assert records["mismatch"].valid is False
    assert "目录名一致" in records["mismatch"].errors[0]
    assert records["oversized"].valid is False
    assert "64 KB" in records["oversized"].errors[0]


def test_skill_api_lists_details_and_persists_project_disable(
    monkeypatch,
    tmp_path: Path,
):
    project_root = tmp_path / "skill-api-project"
    project_skill = _write_skill(
        project_root / ".claude" / "skills",
        "review",
        extra=(
            "version: '1'\n"
            "argument-hint: '[范围]'\n"
            "when_to_use: 用户要求审查代码时\n"
            "allowed-tools: [read_file]\n"
            "paths: [src/**/*.py]\n"
        ),
    )
    user_skill_root = get_settings().user_skills_dir
    user_skill = _write_skill(user_skill_root, "shared", description="用户共享")
    try:
        with TestClient(app) as client:
            authenticate(client)
            project = create_project(client, project_root)
            endpoint = f"/api/projects/{project['id']}/skills"

            listed = client.get(endpoint)
            assert listed.status_code == 200
            items = {item["name"]: item for item in listed.json()}
            assert items["review"]["enabled"] is True
            assert items["review"]["removable"] is True
            assert items["review"]["source"] == "project"
            assert items["review"]["allowed_tools"] == ["read_file"]
            assert items["review"]["paths"] == ["src/**/*.py"]
            assert items["shared"]["source"] == "user"
            assert items["skill-creator"]["source"] == "system"
            assert items["skill-installer"]["source"] == "system"
            assert items["skill-creator"]["removable"] is False
            assert items["skill-installer"]["removable"] is False
            assert "content" not in items["review"]

            detail = client.get(f"{endpoint}/review")
            assert detail.status_code == 200
            assert detail.json()["content"] == "按顺序检查当前代码。"
            revealed: list[Path] = []
            monkeypatch.setattr(
                "app.features.skills.router.reveal_in_file_manager",
                lambda path: revealed.append(path),
            )
            assert client.post(f"{endpoint}/review/reveal").status_code == 204
            assert revealed == [project_skill.parent.resolve()]

            stale = client.put(
                f"{endpoint}/review",
                json={"enabled": False, "expected_sha256": "0" * 64},
            )
            assert stale.status_code == 409
            assert stale.json()["detail"]["code"] == "skill_changed"

            disabled = client.put(
                f"{endpoint}/review",
                json={
                    "enabled": False,
                    "expected_sha256": items["review"]["sha256"],
                },
            )
            assert disabled.status_code == 200
            assert disabled.json()["enabled"] is False
            refreshed = {item["name"]: item for item in client.get(endpoint).json()}
            assert refreshed["review"]["enabled"] is False

            enabled = client.put(
                f"{endpoint}/review",
                json={
                    "enabled": True,
                    "expected_sha256": hashlib.sha256(project_skill.read_bytes()).hexdigest(),
                },
            )
            assert enabled.status_code == 200
            assert enabled.json()["enabled"] is True
            protected = client.delete(
                f"{endpoint}/skill-installer",
                params={"expected_sha256": items["skill-installer"]["sha256"]},
            )
            assert protected.status_code == 409
            assert protected.json()["detail"]["code"] == "skill_managed"
            removed = client.delete(
                f"{endpoint}/review",
                params={"expected_sha256": items["review"]["sha256"]},
            )
            assert removed.status_code == 204
            assert not project_skill.parent.exists()
            assert client.get(f"{endpoint}/review").status_code == 404
    finally:
        user_skill.unlink(missing_ok=True)
        user_skill.parent.rmdir()


def test_bundled_management_skills_are_valid_system_skills():
    records = load_bundled_skills()

    assert set(records) == BUNDLED_SKILL_NAMES
    assert all(record.source == "system" for record in records.values())
    assert all(record.valid and record.content for record in records.values())
    assert all(record.allowed_tools == () for record in records.values())
    catalog = SkillCatalogSnapshot(
        skills=tuple(
            SkillSnapshot.from_record(
                record,
                content_tokens=token_count(record.content or ""),
            )
            for record in records.values()
        )
    )
    message = catalog_system_message(catalog, context_window=200_000)
    assert message is not None
    assert "权威目录" in message["content"]
    assert "不得搜索工作区" in message["content"]
    assert "skill-creator" in message["content"]
    assert "skill-installer" in message["content"]
    tool_names = {
        "edit_file",
        "find_files",
        "install_skill",
        "invoke_skill",
        "read_file",
        "read_tool_output",
        "shell",
        "web_fetch",
        "web_search",
    }
    assert "install_skill" not in skill_tool_allowlist(tool_names, None, catalog)
    installer = catalog.get("skill-installer")
    creator = catalog.get("skill-creator")
    assert installer is not None
    assert creator is not None
    activation = SkillActivation(
        skill=installer,
        invocation="model",
    )
    active_tools = skill_tool_allowlist(tool_names, activation, catalog)
    assert active_tools == [
        "find_files",
        "install_skill",
        "read_file",
        "read_tool_output",
        "web_fetch",
        "web_search",
    ]
    creator_tools = skill_tool_allowlist(
        tool_names,
        SkillActivation(skill=creator, invocation="model"),
        catalog,
    )
    assert "install_skill" in creator_tools


@pytest.mark.asyncio
async def test_skill_installer_blocks_workspace_mutation_at_call_guard():
    records = load_bundled_skills()
    installer = SkillSnapshot.from_record(
        records["skill-installer"],
        content_tokens=token_count(records["skill-installer"].content or ""),
    )
    catalog = SkillCatalogSnapshot(skills=(installer,))
    allowlist = skill_tool_allowlist(
        {"edit_file", "install_skill", "shell", "web_search"},
        SkillActivation(skill=installer, invocation="model"),
        catalog,
    )
    state = ToolLoopState([], tool_allowlist=allowlist)
    guard = SkillToolGuard(state)

    edit_decision = await guard.evaluate(
        ToolContext("run"),
        "edit_file",
        {},
        "edit",
        1,
    )
    install_decision = await guard.evaluate(
        ToolContext("run"),
        "install_skill",
        {},
        "install",
        1,
    )

    assert edit_decision.action == "deny"
    assert install_decision.action == "allow"


def test_bundled_skill_cannot_be_shadowed_or_installed(tmp_path: Path, monkeypatch):
    project_root = tmp_path / "project"
    user_root = tmp_path / "user-skills"
    _write_skill(user_root, "skill-creator", description="用户副本")
    _write_skill(
        project_root / ".claude" / "skills",
        "skill-creator",
        description="项目副本",
    )

    records = load_effective_skills(project_root, user_root)

    assert records["skill-creator"].source == "system"
    assert records["skill-creator"].shadowed_source == "project"
    monkeypatch.setattr(
        "app.features.skills.install.get_settings",
        lambda: SimpleNamespace(user_skills_dir=user_root),
    )
    with SessionLocal() as session:
        with pytest.raises(SkillInstallError, match="应用内置"):
            install_skill_from_workspace(
                session,
                project_id="unused",
                workspace=Workspace.open(str(project_root)),
                source_path=".claude/skills/skill-creator",
                scope="user",
            )


def test_loader_accepts_claude_code_and_codex_frontmatter(tmp_path: Path):
    root = tmp_path / "skills"
    long_description = "处理办公文档并保留版式。" * 30
    _write_skill(
        root,
        "office",
        description=long_description,
        extra=(
            "license: Complete terms in LICENSE.txt\n"
            "compatibility: Requires Python 3.11\n"
            "metadata:\n"
            "  short-description: 处理办公文档\n"
            "paths: '**/*.docx, **/*.pdf'\n"
        ),
    )

    record = load_skill_root(root, "user")["office"]

    assert record.valid is True
    assert record.description == long_description
    assert record.paths == ("**/*.docx", "**/*.pdf")
    unnamed = root / "directory-name" / "SKILL.md"
    unnamed.parent.mkdir()
    unnamed.write_text(
        "---\ndescription: 由目录名提供命令名称\n---\n\n# Workflow\n",
        encoding="utf-8",
    )
    assert load_skill_root(root, "user")["directory-name"].valid is True


def test_path_routing_uses_skill_owned_patterns_without_extension_table():
    pdf = SkillSnapshot(
        name="document-reader",
        description="读取版式文档",
        paths=("documents/**", "**/*.pdf"),
        source="project",
        root="D:/skills/document-reader",
        relative_path=".claude/skills/document-reader/SKILL.md",
        sha256="a" * 64,
        content_tokens=100,
    )
    catalog = SkillCatalogSnapshot(skills=(pdf,))
    content = r"C:\Users\Wayne\Desktop\candidate resume.pdf 这份材料怎么样"

    paths = referenced_paths(content)

    assert paths[-1].endswith("resume.pdf")
    assert path_matches(pdf.paths, paths[-1])
    assert unique_path_skill(catalog, content) == pdf
    message = catalog_system_message(catalog, context_window=200_000)
    assert message is not None and "**/*.pdf" in message["content"]


def test_activation_prompt_keeps_only_runtime_specific_skill_guidance():
    skill = SkillSnapshot(
        name="document-reader",
        description="读取文档",
        source="project",
        root="D:/skills/document-reader",
        relative_path=".claude/skills/document-reader/SKILL.md",
        sha256="a" * 64,
        content_tokens=100,
    )
    message = activation_context_message(
        SkillActivation(skill=skill, invocation="model"),
        "运行 ${CLAUDE_SKILL_DIR}/scripts/read.py 处理输入文件。",
    )
    content = message["content"]

    assert "SKILL.md 正文已完整注入" in content
    assert "Skill 根目录（实际文件系统路径）" in content
    assert "D:/skills/document-reader" in content
    assert "${CLAUDE_SKILL_DIR}" not in content
    assert "D:/skills/document-reader/scripts/read.py" in content
    assert "@skill/" not in content
    assert "@attachment/" not in content
    assert "@workspace/" not in content
    assert "PowerShell 7" in content
    assert "Bash 管道、head、/tmp" in content
    assert "run_skill_script" not in content


def test_claude_allowed_tool_names_map_to_native_tools():
    assert skill_preapproved_tools(
        ["Read", "Edit", "Write", "Bash", "Grep", "Glob", "WebFetch", "WebSearch"]
    ) == frozenset(
        {
            "read_file",
            "edit_file",
            "shell",
            "search_code",
            "find_files",
            "web_fetch",
            "web_search",
        }
    )


def test_path_routing_leaves_overlapping_workflows_for_semantic_choice():
    common = dict(
        description="处理文档",
        paths=("**/*.pdf",),
        source="project",
        root="D:/skills",
        relative_path=".claude/skills/shared/SKILL.md",
        content_tokens=100,
    )
    catalog = SkillCatalogSnapshot(
        skills=(
            SkillSnapshot(name="pdf-read", sha256="a" * 64, **common),
            SkillSnapshot(name="resume-review", sha256="b" * 64, **common),
        )
    )

    assert unique_path_skill(catalog, "检查 `resume.pdf`") is None


def test_run_activates_unique_path_skill_before_first_model_call(tmp_path: Path):
    project_root = tmp_path / "path-routed-project"
    _write_skill(
        project_root / ".claude" / "skills",
        "document-reader",
        description="读取和检查文档",
        extra="paths: ['**/*.pdf']\n",
    )
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, project_root)
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        accepted = post_run(
            client,
            conversation["id"],
            {"content": r"C:\Users\Wayne\Desktop\candidate.pdf 这份材料怎么样"},
        )

    assert accepted.status_code == 202
    run = accepted.json()["run"]
    assert run["active_skill"]["name"] == "document-reader"
    assert run["skill_catalog_tokens"] > 0


@pytest.mark.asyncio
async def test_skill_can_be_invoked_after_read_only_discovery():
    state = ToolLoopState(
        [],
        tool_calls_used=2,
        tool_allowlist=["invoke_skill", "read_file"],
    )

    decision = await SkillToolGuard(state).evaluate(
        ToolContext("run"),
        "invoke_skill",
        {"skill": "document-reader"},
        "fingerprint",
        1,
    )

    assert decision.action == "allow"


def test_user_skill_install_is_atomic_and_reenables_current_project(
    tmp_path: Path,
    monkeypatch,
):
    project_root = tmp_path / "skill-install-project"
    source_root = project_root / "downloaded"
    _write_skill(source_root, "portable", description="跨项目复用的 Skill")
    (source_root / "portable" / "reference.md").write_text(
        "参考内容",
        encoding="utf-8",
    )
    user_root = tmp_path / "user-skills"
    monkeypatch.setattr(
        "app.features.skills.install.get_settings",
        lambda: SimpleNamespace(user_skills_dir=user_root),
    )
    assert InstallSkillInput(source="downloaded/portable").scope == "user"
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, project_root)
    with SessionLocal() as session:
        session.add(
            ProjectDisabledSkill(
                project_id=project["id"],
                skill_name="portable",
                disabled_at=utcnow(),
            )
        )
        session.commit()
        installed = install_skill_from_workspace(
            session,
            project_id=project["id"],
            workspace=Workspace.open(str(project_root)),
            source_path="downloaded/portable",
            scope="user",
        )
        session.commit()
        assert (
            session.get(
                ProjectDisabledSkill,
                (project["id"], "portable"),
            )
            is None
        )

    assert installed.scope == "user"
    assert installed.record.valid is True
    assert (user_root / "portable" / "SKILL.md").is_file()
    assert (user_root / "portable" / "reference.md").read_text(encoding="utf-8") == "参考内容"


@pytest.mark.asyncio
async def test_installer_accepts_github_repository_without_workspace_copy(
    tmp_path: Path,
    monkeypatch,
):
    project_root = tmp_path / "github-install-project"
    project_root.mkdir()
    remote_root = tmp_path / "prepared-github"
    _write_skill(remote_root, "review", description="直接安装的 Skill")
    user_root = tmp_path / "user-skills"
    monkeypatch.setattr(
        "app.features.skills.install.get_settings",
        lambda: SimpleNamespace(user_skills_dir=user_root),
    )

    @asynccontextmanager
    async def prepared_sources(url: str, *, blocked_domains):
        assert url == "https://github.com/owner/repo"
        assert blocked_domains == ()
        yield (remote_root / "review",)

    monkeypatch.setattr(
        "app.features.skills.tools.github_skill_directories",
        prepared_sources,
    )
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, project_root)
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        run_id = post_run(
            client,
            conversation["id"],
            {
                "content": "/skill-installer 从 GitHub 安装一个 Skill",
                "requested_skill": "skill-installer",
                "skill_arguments": "从 GitHub 安装一个 Skill",
            },
        ).json()["run"]["id"]

    workspace = Workspace.open(str(project_root))
    spec = ToolRegistry(skill_tools(run_id, workspace)).get("install_skill")
    result = await spec.handler(
        ToolContext(run_id),
        spec.validate({"source": "https://github.com/owner/repo"}),
    )

    assert result.model_payload["installed"] == ["review"]
    assert result.workspace_changes == ()
    assert (user_root / "review" / "SKILL.md").is_file()
    assert not (project_root / "temp-skills").exists()


@pytest.mark.skipif(
    os.name != "nt" or shutil.which("pwsh") is None,
    reason="Skill Shell chain requires PowerShell 7",
)
@pytest.mark.asyncio
async def test_active_skill_script_uses_generic_shell_resource_protocol(tmp_path: Path):
    project_root = tmp_path / "skill-shell-project"
    skill_file = _write_skill(
        project_root / ".claude" / "skills",
        "text-reader",
        extra="allowed-tools: [shell]\n",
        body="使用脚本读取输入。",
    )
    scripts = skill_file.parent / "scripts"
    scripts.mkdir()
    (scripts / "read.py").write_text(
        "from pathlib import Path\n"
        "import sys\n"
        "print(Path(sys.argv[1]).read_text(encoding='utf-8'))\n",
        encoding="utf-8",
    )
    (project_root / "input.txt").write_text("通用脚本执行", encoding="utf-8")
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, project_root)
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        run_id = post_run(
            client,
            conversation["id"],
            {
                "content": "/text-reader 读取 input.txt",
                "requested_skill": "text-reader",
                "skill_arguments": "读取 input.txt",
            },
        ).json()["run"]["id"]

    workspace = Workspace.open(str(project_root))
    policy = default_shell_policy()
    runtime = ToolRuntime(
        ToolRegistry([shell_tool(workspace)]),
        policy=ShellPermissionPolicy(
            workspace,
            policy,
            policy_hash(policy),
            preapproved_tools=lambda: frozenset({"shell"}),
        ),
    )
    executable = str(sys.executable).replace("'", "''")
    script_path = str((scripts / "read.py").resolve()).replace("'", "''")
    input_path = str((project_root / "input.txt").resolve()).replace("'", "''")
    command = f"& '{executable}' '{script_path}' '{input_path}'"
    prepared = runtime.prepare("shell", {"command": command})
    decision = (await runtime.preflight(ToolContext(run_id), [("call", prepared)]))["call"]

    try:
        assert decision.action == "allow"
        plan = decision.execution_context["shell_plan"]
        assert plan["command"] == command
        invoked = await runtime.invoke(
            ToolContext(run_id),
            prepared,
            artifact_call_id="call",
            preflight_context=decision.execution_context,
        )
        assert invoked.result.data["exit_code"] == 0
        assert invoked.result.data["stdout_tail"].strip() == "通用脚本执行"
    finally:
        delete_run_artifacts([run_id])


def test_skill_catalog_compacts_without_loading_manual_only_bodies():
    skills = []
    for index in range(30):
        skills.append(
            SkillSnapshot(
                name=f"auto-{index:02d}",
                description="自动工作流说明" * 30,
                model_invocable=True,
                source="project",
                root="D:/skills",
                relative_path=f"skills/auto-{index:02d}/SKILL.md",
                sha256=f"{index:064x}",
                content_tokens=2_000,
            )
        )
    skills.append(
        SkillSnapshot(
            name="manual-only",
            description="只允许显式调用",
            model_invocable=False,
            source="user",
            root="D:/skills",
            relative_path="skills/manual-only/SKILL.md",
            sha256="f" * 64,
            content_tokens=100,
        )
    )

    message = catalog_system_message(
        SkillCatalogSnapshot(skills=tuple(skills)),
        context_window=25_600,
    )

    assert message is not None
    assert token_count(message["content"]) <= 256
    assert "manual-only" not in message["content"]
    assert "auto-00" in message["content"]
    assert "未披露" in message["content"]


def test_explicit_skill_is_snapshotted_before_first_model_call(tmp_path: Path):
    project_root = tmp_path / "manual-skill-project"
    _write_skill(
        project_root / ".claude" / "skills",
        "review",
        extra="allowed-tools: [read_file]\n",
    )
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, project_root)
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        accepted = post_run(
            client,
            conversation["id"],
            {
                "content": "/review backend",
                "requested_skill": "review",
                "skill_arguments": "backend",
            },
        )
        assert accepted.status_code == 202
        run = accepted.json()["run"]
        assert run["tool_schema_tokens"] > 0
        assert run["active_skill"] == {
            "name": "review",
            "version": "",
            "source": "project",
            "sha256": run["active_skill"]["sha256"],
            "invocation": "manual",
        }
        assert run["active_skill_tokens"] > 0
        skill_event = next(
            event
            for event in client.get(f"/api/runs/{run['id']}/events").json()
            if event["event_type"] == "skill_activated"
        )
        assert skill_event["title"] == "review"
        assert {"label": "调用方式", "value": "manual"} in skill_event["fields"]
        budget = client.post(
            f"/api/projects/{project['id']}/context-preview",
            json={
                "profile_id": conversation["chat_profile_id"],
                "conversation_id": conversation["id"],
            },
        ).json()
        assert budget["skill_catalog_tokens"] > 0
        assert budget["active_skill_tokens"] == run["active_skill_tokens"]
        assert budget["tool_schema_tokens"] == run["tool_schema_tokens"]
        _write_skill(
            project_root / ".claude" / "skills",
            "review",
            extra="allowed-tools: [read_file]\n",
            body="这是运行创建后的新内容。",
        )
        with SessionLocal() as session:
            stored = session.get(ConversationRun, run["id"])
            active = json.loads(stored.active_skill_json)
            assert "content" not in active["skill"]
            blob = session.get(SkillContentBlob, active["skill"]["sha256"])
            assert blob.content == "按顺序检查当前代码。"
            assert '"skills":[{' in stored.skill_catalog_json
            assert "content" not in json.loads(stored.skill_catalog_json)["skills"][0]
            count = session.scalar(
                select(func.count())
                .select_from(SkillContentBlob)
                .where(SkillContentBlob.sha256 == active["skill"]["sha256"])
            )
            assert count == 1


def test_large_manual_skill_is_admitted_by_context_budget(tmp_path: Path):
    project_root = tmp_path / "large-manual-skill"
    _write_skill(
        project_root / ".claude" / "skills",
        "long-workflow",
        body="step\n" * 7_000,
    )
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, project_root)
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        accepted = post_run(
            client,
            conversation["id"],
            {
                "content": "/long-workflow",
                "requested_skill": "long-workflow",
            },
        )

    assert accepted.status_code == 202
    run = accepted.json()["run"]
    assert run["skill_catalog_tokens"] > 0
    with SessionLocal() as session:
        stored = session.get(ConversationRun, run["id"])
        active = SkillActivation.model_validate_json(stored.active_skill_json)
        assert active.skill.content_tokens > 6_000


@pytest.mark.asyncio
async def test_model_skill_activation_updates_state_and_lifecycle_scope(tmp_path: Path):
    project_root = tmp_path / "automatic-skill-project"
    skill_file = _write_skill(
        project_root / ".claude" / "skills",
        "review",
        extra="allowed-tools: [read_file]\n",
    )
    (skill_file.parent / "reference.md").write_text("第一行\n第二行\n", encoding="utf-8")
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, project_root)
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        accepted = post_run(
            client,
            conversation["id"],
            {"content": "检查代码"},
        ).json()
        run_id = accepted["run"]["id"]

    workspace = Workspace.open(str(project_root))
    registry = ToolRegistry(
        [
            *chat_workspace_tools(
                workspace,
            ),
            *skill_tools(run_id, workspace),
        ]
    )
    with SessionLocal() as session:
        stored = session.get(ConversationRun, run_id)
        stored.status = "running"
        catalog = SkillCatalogSnapshot.model_validate_json(stored.skill_catalog_json)
        catalog_message = catalog_system_message(catalog, context_window=200_000)
        schema_tokens = stored.tool_schema_tokens
        schema_hash = stored.tool_schema_hash
        session.commit()
    state = ToolLoopState(
        [
            {"role": "system", "content": "基础规则"},
            catalog_message,
            {"role": "user", "content": "检查"},
        ],
        tool_allowlist=sorted(registry.names),
        input_limit=180_000,
        tool_schema_tokens=schema_tokens,
    )

    class Client:
        calls = 0
        schema_names = None

        async def tool_decision_with_usage(self, messages, tools, **_kwargs):
            self.calls += 1
            names = {item["function"]["name"] for item in tools}
            if self.calls == 1:
                self.schema_names = names
                assert "invoke_skill" in names
                assert any(
                    str(item.get("content") or "").startswith("以下是本次运行已启用 Skill")
                    for item in messages
                )
                assert not any(
                    "按顺序检查当前代码" in str(item.get("content") or "") for item in messages
                )
                return {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "skill-call",
                            "function": {
                                "name": "invoke_skill",
                                "arguments": '{"skill":"review"}',
                            },
                        }
                    ],
                }, {}
            assert names == self.schema_names
            assert any("按顺序检查当前代码" in str(item.get("content") or "") for item in messages)
            assert any(
                str(item.get("content") or "").startswith("以下是本次运行已启用 Skill")
                for item in messages
            )
            assert messages[-1]["role"] == "user"
            assert "按顺序检查当前代码" in messages[-1]["content"]
            return {"content": "检查完成", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    client = Client()
    outcome = await run_tool_loop(
        client,
        state,
        ToolRuntime(registry, call_guard=SkillToolGuard(state)),
        ToolContext(run_id),
        max_rounds=4,
        max_tool_calls=4,
        max_output_tokens=2_000,
        max_tool_result_tokens=8_000,
        max_context_tokens=179_000,
        thinking_effort="off",
        observer=observe,
        after_tool=skill_after_tool(run_id, registry),
    )

    assert outcome.content == "检查完成"
    assert client.calls == 2
    assert state.active_skill["skill"]["name"] == "review"
    assert state.tool_allowlist == sorted(registry.names - {"invoke_skill", "install_skill"})
    assert not any("按顺序检查当前代码" in item["content"] for item in state.initial_messages)
    assert any(
        str(item.get("content") or "").startswith("以下是本次运行已启用 Skill")
        for item in state.initial_messages
    )
    assert state.groups[0]["internal_messages"][0]["role"] == "user"
    assert "按顺序检查当前代码" in state.groups[0]["internal_messages"][0]["content"]
    restored = ToolLoopState.from_dict(state.to_dict())
    assert restored.active_skill == state.active_skill
    assert restored.tool_allowlist == state.tool_allowlist
    assert restored.initial_messages == state.initial_messages
    assert restored.groups == state.groups
    read_spec = registry.get("read_file")
    skill_reference = str((skill_file.parent / "reference.md").resolve())
    read_result = await read_spec.handler(
        ToolContext(run_id),
        read_spec.validate({"path": skill_reference}),
    )
    assert read_result.model_payload["content"].splitlines() == ["第一行", "第二行"]
    with pytest.raises(ToolFailure, match="文件"):
        await read_spec.handler(
            ToolContext(run_id),
            read_spec.validate({"path": str(skill_file.parent.resolve())}),
        )
    task_tool = await SkillToolGuard(state).evaluate(
        ToolContext(run_id),
        "edit_file",
        {},
        "fingerprint",
        1,
    )
    repeated_skill = await SkillToolGuard(state).evaluate(
        ToolContext(run_id),
        "invoke_skill",
        {},
        "fingerprint",
        1,
    )
    assert task_tool.action == "allow"
    assert repeated_skill.action == "deny"
    with SessionLocal() as session:
        stored = session.get(ConversationRun, run_id)
        assert stored.active_skill_tokens > 0
        assert stored.skill_catalog_tokens > 0
        assert stored.tool_schema_tokens == state.tool_schema_tokens
        assert stored.tool_schema_hash == schema_hash
        assert '"invocation":"model"' in stored.active_skill_json


@pytest.mark.asyncio
async def test_model_skill_budget_rejection_does_not_commit_activation(tmp_path: Path):
    project_root = tmp_path / "skill-budget-project"
    _write_skill(project_root / ".claude" / "skills", "review")
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, project_root)
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        run_id = post_run(
            client,
            conversation["id"],
            {"content": "检查代码"},
        ).json()["run"]["id"]

    workspace = Workspace.open(str(project_root))
    registry = ToolRegistry(
        [
            *chat_workspace_tools(workspace),
            *skill_tools(run_id, workspace),
        ]
    )
    spec = registry.get("invoke_skill")
    result = await spec.handler(
        ToolContext(run_id),
        spec.validate({"skill": "review"}),
    )
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        run.status = "running"
        catalog = SkillCatalogSnapshot.model_validate_json(run.skill_catalog_json)
        message = catalog_system_message(catalog, context_window=200_000)
        session.commit()
    state = ToolLoopState(
        [
            {"role": "system", "content": "基础规则"},
            message,
            {"role": "user", "content": "检查代码"},
        ],
        tool_allowlist=sorted(registry.names),
        input_limit=5_000,
        tool_schema_tokens=1_000,
    )

    with pytest.raises(ToolFailure, match="低于 10000"):
        skill_after_tool(run_id, registry)(
            InvokedTool("invoke_skill", "Skill", [], result),
            state,
            {"role": "assistant", "content": "", "tool_calls": []},
            {"role": "tool", "tool_call_id": "skill", "content": "{}"},
            4_000,
        )

    assert state.active_skill is None
    assert state.skill_invocation_attempted is True
    assert "invoke_skill" in state.tool_allowlist
    denied = await SkillToolGuard(state).evaluate(
        ToolContext(run_id),
        "invoke_skill",
        {},
        "fingerprint",
        1,
    )
    assert denied.action == "deny"
    assert any(
        str(item.get("content") or "").startswith("以下是本次运行已启用 Skill")
        for item in state.initial_messages
    )
    with SessionLocal() as session:
        stored = session.get(ConversationRun, run_id)
        assert stored.active_skill_json == "{}"
        assert stored.active_skill_tokens == 0


def test_read_only_tool_preserves_late_skill_activation(tmp_path: Path):
    project_root = tmp_path / "skill-release-project"
    _write_skill(project_root / ".claude" / "skills", "review")
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, project_root)
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        run_id = post_run(
            client,
            conversation["id"],
            {"content": "读取代码"},
        ).json()["run"]["id"]
    workspace = Workspace.open(str(project_root))
    registry = ToolRegistry(
        [
            *chat_workspace_tools(workspace),
            *skill_tools(run_id, workspace),
        ]
    )
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        run.status = "running"
        catalog = SkillCatalogSnapshot.model_validate_json(run.skill_catalog_json)
        message = catalog_system_message(catalog, context_window=200_000)
        session.commit()
    state = ToolLoopState(
        [
            {"role": "system", "content": "基础规则"},
            message,
            {"role": "user", "content": "读取代码"},
        ],
        tool_allowlist=sorted(registry.names),
        input_limit=180_000,
        tool_schema_tokens=1_000,
    )

    skill_after_tool(run_id, registry)(
        InvokedTool("read_file", "读取文件", [], ToolResult({}, "完成")),
        state,
        {"role": "assistant", "content": "", "tool_calls": []},
        {"role": "tool", "tool_call_id": "read", "content": "{}"},
        179_000,
    )

    assert "invoke_skill" in state.tool_allowlist
    assert any(
        str(item.get("content") or "").startswith("以下是本次运行已启用 Skill")
        for item in state.initial_messages
    )
    with SessionLocal() as session:
        stored = session.get(ConversationRun, run_id)
        assert stored.skill_catalog_tokens > 0
