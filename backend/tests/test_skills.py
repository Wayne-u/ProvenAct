from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.features.skills.loader import BUILTIN_SKILLS_ROOT, load_effective_skills
from app.features.skills.policy import SkillToolGuard
from app.features.skills.runtime import (
    SkillActivation,
    SkillCatalogSnapshot,
    SkillSnapshot,
    catalog_system_message,
)
from app.features.skills.storage import SkillContentBlob
from app.ingestion.chunking import token_count
from app.features.skills.tools import skill_tools
from app.features.chat.runs.models import ConversationRun
from app.features.chat.runs.skill_transition import skill_after_tool
from app.main import app
from app.persistence.database import SessionLocal
from app.runtime.tools.contracts import (
    InvokedTool,
    ToolContext,
    ToolInputError,
    ToolRegistry,
    ToolResult,
)
from app.runtime.tools.loop import run_tool_loop
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import ToolLoopState
from app.runtime.workspace.paths import Workspace
from app.features.tools.workspace_tools import chat_workspace_tools
from tests.api_client import authenticate, create_project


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
        "---\n"
        f"name: {name}\n"
        f"description: {description}\n"
        f"{extra}"
        "---\n\n"
        f"{body}\n",
        encoding="utf-8",
    )
    return path


def test_skill_loader_uses_three_level_precedence_without_fallback(tmp_path: Path):
    system_root = tmp_path / "system-skills"
    user_root = tmp_path / "user-skills"
    project_root = tmp_path / "project"
    _write_skill(system_root, "review", description="内置版本")
    _write_skill(system_root, "system-only", description="仅内置")
    _write_skill(user_root, "review", description="用户版本")
    project_path = _write_skill(
        project_root / ".claude" / "skills",
        "review",
        description="项目版本",
    )
    _write_skill(user_root, "shared", description="共享 Skill")

    records = load_effective_skills(project_root, user_root, system_root)

    assert set(records) == {"review", "shared", "system-only"}
    assert records["review"].source == "project"
    assert records["review"].description == "项目版本"
    assert records["review"].shadowed_source == "user"
    assert records["shared"].source == "user"
    assert records["system-only"].source == "system"

    project_path.write_text("---\nname: wrong\n---\nbody\n", encoding="utf-8")
    records = load_effective_skills(project_root, user_root, system_root)
    assert records["review"].source == "project"
    assert records["review"].valid is False
    assert records["review"].shadowed_source == "user"


def test_skill_loader_rejects_invalid_and_oversized_files(tmp_path: Path):
    project_root = tmp_path / "project"
    skill_root = project_root / ".claude" / "skills"
    _write_skill(skill_root, "valid", extra="allowed-tools: [read_file, search_code]\n")
    _write_skill(skill_root, "unknown", extra="hooks: {}\n")
    _write_skill(skill_root, "mismatch", extra="", body="内容")
    mismatch = skill_root / "mismatch" / "SKILL.md"
    mismatch.write_text(
        "---\nname: another\ndescription: 不匹配\n---\n正文\n", encoding="utf-8"
    )
    oversized = _write_skill(skill_root, "oversized")
    oversized.write_bytes(oversized.read_bytes() + b"x" * (64 * 1024))

    records = load_effective_skills(
        project_root,
        tmp_path / "missing-user",
        tmp_path / "missing-system",
    )

    assert records["valid"].valid is True
    assert records["valid"].allowed_tools == ("read_file", "search_code")
    assert records["unknown"].valid is False
    assert "Extra inputs" in records["unknown"].errors[0]
    assert records["mismatch"].valid is False
    assert "目录名一致" in records["mismatch"].errors[0]
    assert records["oversized"].valid is False
    assert "64 KB" in records["oversized"].errors[0]


def test_skill_api_lists_details_and_persists_project_disable(tmp_path: Path):
    project_root = tmp_path / "skill-api-project"
    project_skill = _write_skill(
        project_root / ".claude" / "skills",
        "review",
        extra=(
            "version: '1'\n"
            "argument-hint: '[范围]'\n"
            "when_to_use: 用户要求审查代码时\n"
            "allowed-tools: [read_file]\n"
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
            assert items["review"]["source"] == "project"
            assert items["review"]["allowed_tools"] == ["read_file"]
            assert items["shared"]["source"] == "user"
            assert items["skill-creator"]["source"] == "system"
            assert items["skill-installer"]["source"] == "system"
            assert "content" not in items["review"]

            detail = client.get(f"{endpoint}/review")
            assert detail.status_code == 200
            assert detail.json()["content"] == "按顺序检查当前代码。"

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
            refreshed = {
                item["name"]: item for item in client.get(endpoint).json()
            }
            assert refreshed["review"]["enabled"] is False

            enabled = client.put(
                f"{endpoint}/review",
                json={
                    "enabled": True,
                    "expected_sha256": hashlib.sha256(
                        project_skill.read_bytes()
                    ).hexdigest(),
                },
            )
            assert enabled.status_code == 200
            assert enabled.json()["enabled"] is True
    finally:
        user_skill.unlink(missing_ok=True)
        user_skill.parent.rmdir()


def test_builtin_skills_are_valid_and_bounded(tmp_path: Path):
    records = load_effective_skills(
        tmp_path / "missing-project",
        tmp_path / "missing-user",
        BUILTIN_SKILLS_ROOT,
    )

    assert set(records) == {"skill-creator", "skill-installer"}
    assert all(record.source == "system" for record in records.values())
    assert all(record.valid and record.content for record in records.values())
    assert "edit_file" in records["skill-creator"].allowed_tools
    assert "shell" in records["skill-installer"].allowed_tools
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
        accepted = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={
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
                "thinking_effort": "off",
            },
        ).json()
        assert budget["skill_catalog_tokens"] == 0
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
        accepted = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={
                "content": "/long-workflow",
                "requested_skill": "long-workflow",
            },
        )

    assert accepted.status_code == 202
    run = accepted.json()["run"]
    assert run["skill_catalog_tokens"] == 0
    with SessionLocal() as session:
        stored = session.get(ConversationRun, run["id"])
        active = SkillActivation.model_validate_json(stored.active_skill_json)
        assert active.skill.content_tokens > 6_000


@pytest.mark.asyncio
async def test_model_skill_activation_updates_state_and_hard_tool_scope(tmp_path: Path):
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
        accepted = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "检查代码"},
        ).json()
        run_id = accepted["run"]["id"]

    registry = ToolRegistry(
        [
            *chat_workspace_tools(
                Workspace.open(str(project_root)),
                shell_enabled=False,
                skill_run_id=run_id,
            ),
            *skill_tools(run_id),
        ]
    )
    with SessionLocal() as session:
        stored = session.get(ConversationRun, run_id)
        stored.status = "running"
        catalog = SkillCatalogSnapshot.model_validate_json(stored.skill_catalog_json)
        catalog_message = catalog_system_message(catalog, context_window=200_000)
        session.commit()
    state = ToolLoopState(
        [
            {"role": "system", "content": "基础规则"},
            catalog_message,
            {"role": "user", "content": "检查"},
        ],
        tool_allowlist=sorted(registry.names),
        input_limit=180_000,
        tool_schema_tokens=1_000,
    )

    class Client:
        calls = 0

        async def tool_decision_with_usage(self, messages, tools, **_kwargs):
            self.calls += 1
            names = {item["function"]["name"] for item in tools}
            if self.calls == 1:
                assert "invoke_skill" in names
                assert any(
                    str(item.get("content") or "").startswith(
                        "以下是本次运行已启用 Skill"
                    )
                    for item in messages
                )
                assert not any(
                    "按顺序检查当前代码" in str(item.get("content") or "")
                    for item in messages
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
            assert names == {"read_file"}
            assert any(
                "按顺序检查当前代码" in str(item.get("content") or "")
                for item in messages
            )
            assert not any(
                str(item.get("content") or "").startswith(
                    "以下是本次运行已启用 Skill"
                )
                for item in messages
            )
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
    assert state.tool_allowlist == ["read_file"]
    assert any("按顺序检查当前代码" in item["content"] for item in state.initial_messages)
    assert not any(
        str(item.get("content") or "").startswith("以下是本次运行已启用 Skill")
        for item in state.initial_messages
    )
    restored = ToolLoopState.from_dict(state.to_dict())
    assert restored.active_skill == state.active_skill
    assert restored.tool_allowlist == state.tool_allowlist
    assert restored.initial_messages == state.initial_messages
    read_spec = registry.get("read_file")
    read_result = await read_spec.handler(
        ToolContext(run_id),
        read_spec.validate({"path": "@skill/reference.md"}),
    )
    assert read_result.model_payload["content"].splitlines() == ["第一行", "第二行"]
    denied = await SkillToolGuard(state).evaluate(
        ToolContext(run_id),
        "edit_file",
        {},
        "fingerprint",
        1,
    )
    assert denied.action == "deny"
    with SessionLocal() as session:
        stored = session.get(ConversationRun, run_id)
        assert stored.active_skill_tokens > 0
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
        run_id = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "检查代码"},
        ).json()["run"]["id"]

    registry = ToolRegistry(
        [
            *chat_workspace_tools(Workspace.open(str(project_root)), shell_enabled=False),
            *skill_tools(run_id),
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

    with pytest.raises(ToolInputError, match="低于 10000"):
        skill_after_tool(run_id, registry)(
            InvokedTool("invoke_skill", "Skill", [], result),
            state,
            {"role": "assistant", "content": "", "tool_calls": []},
            {"role": "tool", "tool_call_id": "skill", "content": "{}"},
            4_000,
        )

    assert state.active_skill is None
    assert state.skill_invocation_attempted is True
    assert "invoke_skill" not in state.tool_allowlist
    assert any(
        str(item.get("content") or "").startswith("以下是本次运行已启用 Skill")
        for item in state.initial_messages
    )
    with SessionLocal() as session:
        stored = session.get(ConversationRun, run_id)
        assert stored.active_skill_json == "{}"
        assert stored.active_skill_tokens == 0


def test_first_task_tool_releases_unactivated_skill_catalog(tmp_path: Path):
    project_root = tmp_path / "skill-release-project"
    _write_skill(project_root / ".claude" / "skills", "review")
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, project_root)
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        run_id = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "读取代码"},
        ).json()["run"]["id"]
    registry = ToolRegistry(
        [
            *chat_workspace_tools(Workspace.open(str(project_root)), shell_enabled=False),
            *skill_tools(run_id),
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

    assert "invoke_skill" not in state.tool_allowlist
    assert not any(
        str(item.get("content") or "").startswith("以下是本次运行已启用 Skill")
        for item in state.initial_messages
    )
    with SessionLocal() as session:
        stored = session.get(ConversationRun, run_id)
        assert stored.skill_catalog_tokens == 0
