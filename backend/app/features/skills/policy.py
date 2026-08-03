from __future__ import annotations

from .runtime import SkillCatalogSnapshot


def skill_tool_allowlist(
    tool_names: set[str],
    catalog: SkillCatalogSnapshot,
) -> list[str]:
    available = set(tool_names)
    if not any(skill.model_invocable for skill in catalog.skills):
        available.discard("invoke_skill")
    return sorted(available)
