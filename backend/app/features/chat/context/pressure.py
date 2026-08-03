from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.features.tools.knowledge import KnowledgeScope
from app.persistence.models import Conversation, ModelProfile
from app.runtime.context import context_limits, serialized_tokens
from app.runtime.tools.contracts import ToolSpec

from .budget import _context_parts, _previous_messages
from .history import run_history_turns


@dataclass(frozen=True)
class ContextPressure:
    input_budget: int
    input_tokens: int
    fixed_tokens: int
    semantic_tokens: int
    conversation_context_tokens: int
    ratio: float


def measure_chat_context_pressure(
    session: Session,
    *,
    knowledge_scopes: tuple[KnowledgeScope, ...],
    conversation: Conversation,
    profile: ModelProfile,
    current_content: str,
    folder_ids: list[str],
    workspace_root: str,
    knowledge_required: bool = False,
    workspace_paths: tuple[str, ...] = (),
    extra_tools: tuple[ToolSpec, ...] = (),
    project_instructions_message: str = "",
    skill_catalog_message: str = "",
    active_skill_message: str = "",
    tool_allowlist: frozenset[str] | None = None,
) -> ContextPressure:
    parts = _context_parts(
        session,
        knowledge_scopes,
        profile,
        conversation,
        folder_ids,
        knowledge_required=knowledge_required,
        workspace_root=workspace_root,
        workspace_paths=workspace_paths,
        extra_tools=extra_tools,
        project_instructions_message=project_instructions_message,
        skill_catalog_message=skill_catalog_message,
        active_skill_message=active_skill_message,
        tool_allowlist=tool_allowlist,
    )
    current = {"role": "user", "content": current_content}
    bare_limits = context_limits(
        profile,
        tools_enabled=bool(parts.registry.names),
    )
    if serialized_tokens([current]) > bare_limits.input_tokens:
        raise ValueError("当前消息超过模型输入上限")
    fixed_tokens = serialized_tokens([*parts.system_messages, current]) + parts.tool_schema_tokens
    limits = context_limits(
        profile,
        fixed_tokens=fixed_tokens,
        tools_enabled=bool(parts.registry.names),
    )
    previous = _previous_messages(session, conversation, None)
    turns = run_history_turns(session, conversation, previous)
    conversation_tokens = serialized_tokens([message for turn in turns for message in turn])
    total = fixed_tokens + conversation_tokens
    return ContextPressure(
        input_budget=limits.input_tokens,
        input_tokens=total,
        fixed_tokens=fixed_tokens,
        semantic_tokens=parts.semantic_tokens,
        conversation_context_tokens=conversation_tokens,
        ratio=total / limits.input_tokens,
    )
