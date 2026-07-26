from __future__ import annotations

import os
import shutil
from pathlib import Path

from app.runtime.workspace.paths import is_link_or_junction

from .loader import BUNDLED_USER_SKILLS_ROOT, load_skill_root
from .models import SkillRecord


BUNDLED_USER_SKILL_NAMES = frozenset({"skill-creator", "skill-installer"})


def skill_is_removable(record: SkillRecord) -> bool:
    return (
        record.source in {"project", "user"}
        and not (
            record.source == "user"
            and record.name in BUNDLED_USER_SKILL_NAMES
        )
    )


def install_bundled_user_skills(user_root: Path) -> None:
    records = load_skill_root(BUNDLED_USER_SKILLS_ROOT, "user")
    if set(records) != BUNDLED_USER_SKILL_NAMES:
        raise RuntimeError("内置用户 Skill 清单不完整")
    invalid = [record for record in records.values() if not record.valid]
    if invalid:
        details = "；".join(
            f"{record.name}: {'；'.join(record.errors)}" for record in invalid
        )
        raise RuntimeError(f"内置用户 Skill 格式无效：{details}")
    user_root.mkdir(parents=True, exist_ok=True)
    for record in records.values():
        destination = user_root / record.name
        if os.path.lexists(destination):
            if is_link_or_junction(destination):
                if destination.is_symlink():
                    destination.unlink()
                else:
                    os.rmdir(destination)
            else:
                shutil.rmtree(destination)
        shutil.copytree(record.root, destination)
    installed = load_skill_root(user_root, "user")
    if any(not installed[name].valid for name in BUNDLED_USER_SKILL_NAMES):
        raise RuntimeError("用户目录中的内置 Skill 格式无效")
