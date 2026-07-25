from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.features.skills.loader import load_effective_skills
from app.main import app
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


def test_skill_loader_uses_project_precedence_without_fallback(tmp_path: Path):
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

    assert list(records) == ["review", "shared"]
    assert records["review"].source == "project"
    assert records["review"].description == "项目版本"
    assert records["review"].shadowed_source == "user"
    assert records["shared"].source == "user"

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
    _write_skill(skill_root, "mismatch", extra="", body="内容")
    mismatch = skill_root / "mismatch" / "SKILL.md"
    mismatch.write_text(
        "---\nname: another\ndescription: 不匹配\n---\n正文\n", encoding="utf-8"
    )
    oversized = _write_skill(skill_root, "oversized")
    oversized.write_bytes(oversized.read_bytes() + b"x" * (64 * 1024))

    records = load_effective_skills(project_root, tmp_path / "missing")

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
            assert client.get(endpoint).json()[0]["enabled"] is False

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
