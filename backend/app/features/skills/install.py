from __future__ import annotations

import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.features.projects.models import ProjectDisabledSkill
from app.runtime.workspace.paths import Workspace, is_link_or_junction

from .loader import BUNDLED_SKILL_NAMES, load_skill_directory
from .models import SkillRecord


InstallScope = Literal["user", "project"]
MAX_SKILL_FILES = 1024
MAX_SKILL_TOTAL_BYTES = 64 * 1024 * 1024


class SkillInstallError(ValueError):
    pass


@dataclass(frozen=True)
class InstalledSkill:
    record: SkillRecord
    scope: InstallScope
    changed_paths: tuple[str, ...]
    changed: bool


def _validate_source_tree(source: Path) -> tuple[str, ...]:
    files: list[str] = []
    total_bytes = 0
    for current, directories, names in os.walk(source, followlinks=False):
        current_path = Path(current)
        for name in directories:
            directory = current_path / name
            if is_link_or_junction(directory):
                raise SkillInstallError("Skill 目录不能包含符号链接或目录联接")
        for name in names:
            path = current_path / name
            relative = path.relative_to(source).as_posix()
            if is_link_or_junction(path):
                raise SkillInstallError("Skill 不能包含符号链接")
            if Workspace.is_sensitive(relative):
                raise SkillInstallError(f"Skill 包含敏感文件：{relative}")
            files.append(relative)
            total_bytes += path.stat().st_size
            if len(files) > MAX_SKILL_FILES:
                raise SkillInstallError(f"Skill 文件不能超过 {MAX_SKILL_FILES} 个")
            if total_bytes > MAX_SKILL_TOTAL_BYTES:
                raise SkillInstallError("Skill 总大小不能超过 64 MiB")
    return tuple(sorted(files))


def install_skill_from_workspace(
    session: Session,
    *,
    project_id: str,
    workspace: Workspace,
    source_path: str,
    scope: InstallScope,
) -> InstalledSkill:
    try:
        source = workspace.resolve(source_path)
    except ValueError as exc:
        raise SkillInstallError(str(exc)) from exc
    return install_skill_from_directory(
        session,
        project_id=project_id,
        workspace=workspace,
        source=source,
        scope=scope,
    )


def install_skill_from_directory(
    session: Session,
    *,
    project_id: str,
    workspace: Workspace,
    source: Path,
    scope: InstallScope,
    allow_unchanged: bool = False,
) -> InstalledSkill:
    if not source.is_dir():
        raise SkillInstallError("Skill 来源目录不存在")
    if is_link_or_junction(source):
        raise SkillInstallError("Skill 来源目录不能是符号链接或目录联接")
    files = _validate_source_tree(source)
    source_record = load_skill_directory(source, source.parent.resolve(), scope)
    if not source_record.valid:
        raise SkillInstallError("；".join(source_record.errors))
    if source_record.name in BUNDLED_SKILL_NAMES:
        raise SkillInstallError(f"Skill {source_record.name} 是应用内置 Skill，不能安装同名副本")

    target_root = (
        get_settings().user_skills_dir
        if scope == "user"
        else workspace.root / ".claude" / "skills"
    )
    target_root.mkdir(parents=True, exist_ok=True)
    destination = target_root / source_record.name
    if os.path.lexists(destination):
        if allow_unchanged and not is_link_or_junction(destination):
            existing = load_skill_directory(destination, target_root.resolve(), scope)
            if existing.valid and existing.sha256 == source_record.sha256:
                session.execute(
                    delete(ProjectDisabledSkill).where(
                        ProjectDisabledSkill.project_id == project_id,
                        ProjectDisabledSkill.skill_name == source_record.name,
                    )
                )
                session.flush()
                return InstalledSkill(
                    existing.with_enabled(True), scope, (), changed=False
                )
        raise SkillInstallError(f"Skill {source_record.name} 已存在，未执行覆盖")

    staging_root = target_root / f".install-{uuid.uuid4().hex}"
    staged = staging_root / source_record.name
    try:
        shutil.copytree(source, staged)
        staged_record = load_skill_directory(staged, staging_root.resolve(), scope)
        if not staged_record.valid:
            raise SkillInstallError("；".join(staged_record.errors))
        staged.replace(destination)
    finally:
        if staging_root.exists():
            shutil.rmtree(staging_root)

    session.execute(
        delete(ProjectDisabledSkill).where(
            ProjectDisabledSkill.project_id == project_id,
            ProjectDisabledSkill.skill_name == source_record.name,
        )
    )
    session.flush()
    record = load_skill_directory(destination, target_root.resolve(), scope)
    changed_paths = (
        tuple(f".claude/skills/{record.name}/{path}" for path in files)
        if scope == "project"
        else ()
    )
    return InstalledSkill(record.with_enabled(True), scope, changed_paths, changed=True)
