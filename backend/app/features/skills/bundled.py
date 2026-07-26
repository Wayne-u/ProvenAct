from __future__ import annotations

import shutil
from pathlib import Path

from .loader import BUNDLED_USER_SKILLS_ROOT, load_skill_root


BUNDLED_USER_SKILL_NAMES = frozenset({"skill-creator", "skill-installer"})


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
        if destination.exists():
            continue
        shutil.copytree(record.root, destination)
