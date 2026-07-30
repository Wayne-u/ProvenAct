from __future__ import annotations

import inspect

from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.policy import (
    AllowAllCallGuard,
    PolicyEvaluation,
    ToolCallGuard,
    merge_policy_evaluations,
)
from app.runtime.tools.state import ToolLoopState

from .runtime import SkillActivation, SkillCatalogSnapshot


_CLAUDE_TOOL_NAMES = {
    "bash": "shell",
    "edit": "edit_file",
    "glob": "find_files",
    "grep": "search_code",
    "read": "read_file",
    "webfetch": "web_fetch",
    "websearch": "web_search",
    "write": "edit_file",
}
_SKILL_INSTALLER_TOOLS = frozenset(
    {"find_files", "install_skill", "read_file", "read_tool_output", "web_fetch", "web_search"}
)


def skill_preapproved_tools(declared: tuple[str, ...] | list[str]) -> frozenset[str]:
    return frozenset(_CLAUDE_TOOL_NAMES.get(name.casefold(), name.casefold()) for name in declared)


def skill_tool_allowlist(
    tool_names: set[str],
    activation: SkillActivation | None,
    catalog: SkillCatalogSnapshot,
) -> list[str]:
    if activation:
        task_tools = tool_names - {"invoke_skill"}
        if activation.skill.name == "skill-installer":
            task_tools &= _SKILL_INSTALLER_TOOLS
        elif activation.skill.name != "skill-creator":
            task_tools.discard("install_skill")
        return sorted(task_tools)
    available = set(tool_names)
    available.discard("install_skill")
    if not any(skill.model_invocable for skill in catalog.skills):
        available.discard("invoke_skill")
    return sorted(available)


class SkillToolGuard:
    def __init__(
        self,
        state: ToolLoopState,
        inner: ToolCallGuard | None = None,
    ) -> None:
        self.state = state
        self.inner = inner or AllowAllCallGuard()

    async def evaluate(
        self,
        context: ToolContext,
        tool_name: str,
        arguments: dict,
        fingerprint: str,
        occurrence: int,
    ) -> PolicyEvaluation:
        allowed = self.state.tool_allowlist
        skill_decision = (
            PolicyEvaluation("deny", "当前 Skill 不允许调用该工具")
            if allowed is not None and tool_name not in allowed
            else PolicyEvaluation("deny", "本次运行已经尝试激活 Skill")
            if tool_name == "invoke_skill" and self.state.skill_invocation_attempted
            else PolicyEvaluation("allow")
        )
        if skill_decision.action == "deny":
            return skill_decision
        evaluated = self.inner.evaluate(
            context,
            tool_name,
            arguments,
            fingerprint,
            occurrence,
        )
        inner_decision = await evaluated if inspect.isawaitable(evaluated) else evaluated
        return merge_policy_evaluations(skill_decision, inner_decision)
