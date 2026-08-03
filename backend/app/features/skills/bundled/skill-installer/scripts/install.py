from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[6]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import select  # noqa: E402

from app.features.network.downloader import WebAccessError  # noqa: E402
from app.features.projects.models import Project  # noqa: E402
from app.features.skills.github_source import (  # noqa: E402
    GitHubSkillSourceError,
    github_skill_directories,
    parse_github_skill_url,
)
from app.features.skills.install import (  # noqa: E402
    InstalledSkill,
    SkillInstallError,
    install_skill_from_directory,
)
from app.persistence.database import SessionLocal  # noqa: E402
from app.runtime.workspace.paths import Workspace, WorkspacePathError  # noqa: E402


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Install validated Skills")
    parser.add_argument("--source", required=True)
    parser.add_argument("--scope", choices=("user", "project"), required=True)
    return parser.parse_args()


def _project(workspace: Workspace) -> Project:
    with SessionLocal() as session:
        project = session.scalar(
            select(Project).where(Project.root_key == str(workspace.root).casefold())
        )
        if not project or project.archived_at is not None:
            raise SkillInstallError("工作区没有对应的活动项目")
        return project


def _install(
    project_id: str,
    workspace: Workspace,
    sources: tuple[Path, ...],
    scope: str,
) -> tuple[list[InstalledSkill], list[dict[str, str]]]:
    installed: list[InstalledSkill] = []
    rejected: list[dict[str, str]] = []
    with SessionLocal() as session:
        for source in sources:
            try:
                installed.append(
                    install_skill_from_directory(
                        session,
                        project_id=project_id,
                        workspace=workspace,
                        source=source,
                        scope=scope,
                        allow_unchanged=True,
                    )
                )
            except SkillInstallError as exc:
                rejected.append({"skill": source.name, "reason": str(exc)})
        session.commit()
    return installed, rejected


def _installed_result(item: InstalledSkill) -> dict[str, str]:
    target = item.record.root.resolve(strict=True)
    if not (target / "SKILL.md").is_file():
        raise SkillInstallError(f"Skill {item.record.name} 安装后校验失败")
    return {
        "name": item.record.name,
        "sha256": item.record.sha256,
        "path": str(target),
        "status": "installed" if item.changed else "unchanged",
    }


async def _run(args: argparse.Namespace) -> dict:
    workspace_root = os.environ.get("PROVENACT_WORKSPACE_ROOT")
    if not workspace_root:
        raise SkillInstallError("安装脚本必须由当前任务的 Shell 执行")
    workspace = Workspace.open(workspace_root)
    project = _project(workspace)
    source = args.source.strip()
    try:
        github_source = parse_github_skill_url(source)
    except GitHubSkillSourceError:
        github_source = None

    if github_source:
        async with github_skill_directories(source, blocked_domains=()) as discovered:
            sources = tuple(discovered)
            installed, rejected = _install(
                project.id,
                workspace,
                sources,
                args.scope,
            )
    elif "://" in source:
        raise SkillInstallError("安装来源只支持 GitHub HTTPS URL 或本机绝对目录")
    else:
        local_source = Path(source)
        if not local_source.is_absolute():
            raise SkillInstallError("本机 Skill 来源必须是绝对目录")
        installed, rejected = _install(
            project.id,
            workspace,
            (local_source.resolve(strict=True),),
            args.scope,
        )

    if not installed:
        detail = "；".join(item["reason"] for item in rejected)
        raise SkillInstallError(detail or "没有可安装的 Skill")
    return {
        "ok": True,
        "scope": args.scope,
        "installed": [_installed_result(item) for item in installed],
        "rejected": rejected,
        "retryable": False,
    }


def main() -> int:
    try:
        result = asyncio.run(_run(_arguments()))
    except (
        GitHubSkillSourceError,
        SkillInstallError,
        WebAccessError,
        WorkspacePathError,
        OSError,
        ValueError,
    ) as exc:
        result = {
            "ok": False,
            "code": getattr(exc, "code", "skill_install_failed"),
            "message": str(exc),
            "retryable": False,
        }
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return 1
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
