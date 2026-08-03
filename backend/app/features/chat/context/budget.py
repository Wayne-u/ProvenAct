from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.ingestion.chunking import token_count
from app.persistence.models import (
    Conversation,
    DocumentFolder,
    Message,
    ModelProfile,
)
from app.runtime.context import ContextLimits, context_limits, serialized_tokens
from app.runtime.tools.contracts import AgentMode, ToolRegistry, ToolSpec
from app.features.tools.knowledge import KnowledgeScope, knowledge_tools
from app.features.chat.capabilities import ChatCapability, ToolPolicy
from app.features.chat.context.models import ContextFact, ContextGeneration, ModelCallUsage
from app.features.chat.context.state import ContextState
from app.features.chat.prompts import (
    agent_mode_message,
    build_chat_system_messages,
    tool_runtime_message,
    workspace_message,
)
from app.features.chat.context.history import history_token_breakdown, run_history_turns
from app.features.chat.attachments import (
    MAX_PROMPT_IMAGES,
    image_block_count,
    limit_history_images,
)
from app.features.tasks.context import active_service_system_message


@dataclass(frozen=True)
class PreparedChatContext:
    messages: list[dict[str, object]]
    limits: ContextLimits
    registry: ToolRegistry
    tool_policy: ToolPolicy
    required_first_tool_names: frozenset[str]
    tool_schema_tokens: int
    skill_catalog_tokens: int
    active_skill_tokens: int


@dataclass(frozen=True)
class ContextBudgetPreview:
    limits: ContextLimits
    used_tokens: int
    system_tokens: int
    semantic_tokens: int
    dialogue_tokens: int
    historical_tool_context_tokens: int
    tool_schema_tokens: int
    skill_catalog_tokens: int
    active_skill_tokens: int
    active_tool_context_tokens: int
    generation: int
    total_input_tokens: int
    total_cached_input_tokens: int
    agent_input_tokens: int
    agent_cached_input_tokens: int


@dataclass(frozen=True)
class _ChatContextParts:
    registry: ToolRegistry
    tool_policy: ToolPolicy
    required_first_tool_names: frozenset[str]
    system_messages: list[dict[str, str]]
    system_tokens: int
    semantic_tokens: int
    tool_schema_tokens: int
    skill_catalog_tokens: int
    active_skill_tokens: int


def _previous_messages(
    session: Session,
    conversation: Conversation,
    current_message_id: str | None,
) -> list[Message]:
    generation = session.get(ContextGeneration, conversation.current_generation_id)
    if not generation:
        raise RuntimeError("会话上下文 generation 无效")
    raw_ids = json.loads(generation.raw_tail_message_ids_json)
    if not raw_ids:
        return []
    messages = list(
        session.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation.id,
                Message.branch_id == conversation.current_branch_id,
                Message.id.in_(raw_ids),
            )
            .order_by(Message.seq)
        )
    )
    if not current_message_id:
        return messages
    for index, message in enumerate(messages):
        if message.id == current_message_id:
            return messages[:index]
    raise RuntimeError("当前消息不属于该对话")


def _folder_names(session: Session, folder_ids: list[str]) -> list[str]:
    if not folder_ids:
        return []
    return list(
        session.scalars(
            select(DocumentFolder.name)
            .where(DocumentFolder.id.in_(folder_ids))
            .order_by(DocumentFolder.name)
        )
    )


def tool_schema_tokens(registry: ToolRegistry) -> int:
    definitions = registry.definitions()
    if not definitions:
        return 0
    return token_count(json.dumps(definitions, ensure_ascii=False, separators=(",", ":")))


def _context_parts(
    session: Session,
    knowledge_scopes: tuple[KnowledgeScope, ...],
    profile: ModelProfile,
    conversation: Conversation | None,
    folder_ids: list[str],
    *,
    knowledge_required: bool,
    workspace_root: str,
    agent_mode: AgentMode = "default",
    workspace_paths: tuple[str, ...] = (),
    extra_tools: tuple[ToolSpec, ...] = (),
    project_instructions_message: str = "",
    skill_catalog_message: str = "",
    active_skill_message: str = "",
    tool_allowlist: frozenset[str] | None = None,
) -> _ChatContextParts:
    knowledge_policy: ToolPolicy = (
        "required"
        if knowledge_scopes and knowledge_required
        else "auto"
        if knowledge_scopes
        else "disabled"
    )
    capability = ChatCapability(
        tool_policy=knowledge_policy,
        folder_ids=tuple(folder_ids),
        knowledge_bases=tuple(
            (scope.knowledge_base_id, scope.knowledge_base_name) for scope in knowledge_scopes
        ),
    )
    knowledge_specs = tuple(knowledge_tools(knowledge_scopes))
    registry = ToolRegistry([*knowledge_specs, *extra_tools])
    effective_names = registry.names
    effective_registry = registry
    tool_policy: ToolPolicy = (
        "required"
        if capability.tool_policy == "required"
        else "auto"
        if effective_names
        else "disabled"
    )
    required_first_tool_names = (
        frozenset(spec.name for spec in knowledge_specs)
        if capability.tool_policy == "required"
        else frozenset()
    )
    state = ""
    rollup = ""
    facts = ""
    parsed_state = ContextState()
    if conversation:
        generation = session.get(ContextGeneration, conversation.current_generation_id)
        if not generation or generation.branch_id != conversation.current_branch_id:
            raise RuntimeError("会话上下文 generation 无效")
        parsed_state = ContextState.model_validate_json(generation.current_state_json)
        if parsed_state != ContextState():
            state = parsed_state.model_dump_json(exclude_none=True)
        if generation.rollup_json != "[]":
            rollup = generation.rollup_json
        fact_ids = json.loads(generation.active_fact_ids_json)
        if fact_ids:
            by_id = {
                item.id: item
                for item in session.scalars(
                    select(ContextFact).where(ContextFact.id.in_(fact_ids))
                )
            }
            if len(by_id) != len(fact_ids):
                raise RuntimeError("会话上下文 generation 的 active facts 无效")
            facts = json.dumps(
                [
                    {"kind": by_id[item].kind, "text": by_id[item].text}
                    for item in fact_ids
                    if item in by_id
                ],
                ensure_ascii=False,
                separators=(",", ":"),
            )
    folder_names = _folder_names(session, folder_ids)
    base_system_messages = build_chat_system_messages(
        capability,
        folder_names=folder_names,
    )
    prompt_messages = build_chat_system_messages(
        capability,
        current_state=state,
        rollup=rollup,
        facts=facts,
        folder_names=folder_names,
    )
    semantic_tokens = max(
        0,
        serialized_tokens(prompt_messages) - serialized_tokens(base_system_messages),
    )
    system_messages = [prompt_messages[0]]
    if effective_names:
        settings = get_settings()
        system_messages.append(
            tool_runtime_message(
                max_calls_per_round=settings.agent_tool_max_calls_per_round,
                shell_foreground_yield_seconds=(
                    settings.shell_foreground_yield_seconds
                    if "shell" in effective_names
                    else None
                ),
            )
        )
    system_messages.append(agent_mode_message(agent_mode))
    system_messages.append(workspace_message(workspace_root))
    if conversation:
        active_services = active_service_system_message(
            session,
            conversation.project_id,
        )
        if active_services:
            system_messages.append({"role": "system", "content": active_services})
    system_messages.extend(prompt_messages[1:])
    if workspace_paths:
        system_messages.append(
            {
                "role": "system",
                "content": (
                    "用户本轮优先关注这些项目内目录："
                    + "、".join(workspace_paths)
                    + "。它们不是权限边界；完成任务所需时仍可访问整个项目。"
                ),
            }
        )
    if parsed_state.workspace_reread_required:
        if "read_file" not in effective_names:
            raise RuntimeError("工作区状态待重读，但当前运行未提供 read_file")
        tool_policy = "required"
        required_first_tool_names = frozenset({"read_file"})
        system_messages.append(
            {
                "role": "system",
                "content": (
                    "上下文与工作区在回退后尚未重新对齐。首批工具调用只能使用 read_file，"
                    "并且必须重新读取以下全部受影响文件："
                    + "、".join(parsed_state.workspace_reread_paths)
                    + "。完成这些读取前不得修改文件、运行测试或声称历史验证仍然有效。"
                ),
            }
        )
    if project_instructions_message:
        system_messages.append(
            {"role": "system", "content": project_instructions_message}
        )
    base_system_tokens = serialized_tokens(system_messages)
    skill_catalog_tokens = 0
    if skill_catalog_message:
        system_messages.append({"role": "system", "content": skill_catalog_message})
        skill_catalog_tokens = serialized_tokens(system_messages) - base_system_tokens
    active_skill_tokens = (
        serialized_tokens([{"role": "user", "content": active_skill_message}])
        if active_skill_message
        else 0
    )
    return _ChatContextParts(
        registry=effective_registry,
        tool_policy=tool_policy,
        required_first_tool_names=required_first_tool_names,
        system_messages=system_messages,
        system_tokens=base_system_tokens - semantic_tokens,
        semantic_tokens=semantic_tokens,
        tool_schema_tokens=tool_schema_tokens(effective_registry),
        skill_catalog_tokens=skill_catalog_tokens,
        active_skill_tokens=active_skill_tokens,
    )


def _recent_history(
    session: Session,
    conversation: Conversation,
    current_message_id: str | None,
    *,
    supports_vision: bool = False,
    current_image_count: int = 0,
) -> tuple[list[dict[str, object]], int]:
    previous = _previous_messages(session, conversation, current_message_id)
    recent_turns = run_history_turns(
        session,
        conversation,
        previous,
        supports_vision=supports_vision,
    )
    history = [message for turn in recent_turns for message in turn]
    if supports_vision:
        history = limit_history_images(
            history,
            MAX_PROMPT_IMAGES - current_image_count,
        )
    return history, serialized_tokens(history) if history else 0


def preview_chat_context(
    session: Session,
    *,
    knowledge_scopes: tuple[KnowledgeScope, ...],
    profile: ModelProfile,
    folder_ids: list[str],
    workspace_root: str,
    knowledge_required: bool = False,
    agent_mode: AgentMode = "default",
    workspace_paths: tuple[str, ...] = (),
    conversation: Conversation | None = None,
    extra_tools: tuple[ToolSpec, ...] = (),
    project_instructions_message: str = "",
    skill_catalog_message: str = "",
    active_skill_message: str = "",
    tool_allowlist: frozenset[str] | None = None,
    tool_schema_tokens_override: int | None = None,
) -> ContextBudgetPreview:
    parts = _context_parts(
        session,
        knowledge_scopes,
        profile,
        conversation,
        folder_ids,
        knowledge_required=knowledge_required,
        workspace_root=workspace_root,
        agent_mode=agent_mode,
        workspace_paths=workspace_paths,
        extra_tools=extra_tools,
        project_instructions_message=project_instructions_message,
        skill_catalog_message=skill_catalog_message,
        active_skill_message=active_skill_message,
        tool_allowlist=tool_allowlist,
    )
    current_tool_schema_tokens = (
        tool_schema_tokens_override
        if tool_schema_tokens_override is not None
        else parts.tool_schema_tokens
    )
    fixed_tokens = serialized_tokens(parts.system_messages) + current_tool_schema_tokens
    limits = context_limits(
        profile,
        fixed_tokens=fixed_tokens,
        tools_enabled=bool(parts.registry.names),
    )

    dialogue_tokens = 0
    historical_tool_context_tokens = 0
    if conversation:
        history, _ = _recent_history(session, conversation, None)
        breakdown = history_token_breakdown(history)
        dialogue_tokens = breakdown.dialogue_tokens
        historical_tool_context_tokens = breakdown.tool_context_tokens

    active_tool_context_tokens = 0
    total_input_tokens = 0
    total_cached_input_tokens = 0
    agent_input_tokens = 0
    agent_cached_input_tokens = 0
    if conversation:
        from app.features.chat.runs.models import ACTIVE_RUN_STATUSES, ConversationRun

        active_run = session.scalar(
            select(ConversationRun).where(
                ConversationRun.conversation_id == conversation.id,
                ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
            )
        )
        if active_run:
            active_tool_context_tokens = active_run.context_tail_tokens
            active_user = session.get(Message, active_run.user_message_id)
            if not active_user:
                raise RuntimeError("活动运行缺少用户消息")
            active_user_tokens = serialized_tokens(
                [{"role": "user", "content": active_user.content}]
            )
            dialogue_tokens += active_user_tokens
        (
            total_input_tokens,
            total_cached_input_tokens,
            agent_input_tokens,
            agent_cached_input_tokens,
        ) = session.execute(
            select(
                func.coalesce(func.sum(ModelCallUsage.input_tokens), 0),
                func.coalesce(func.sum(ModelCallUsage.cached_input_tokens), 0),
                func.coalesce(
                    func.sum(ModelCallUsage.input_tokens).filter(
                        ModelCallUsage.purpose == "tool_decision"
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(ModelCallUsage.cached_input_tokens).filter(
                        ModelCallUsage.purpose == "tool_decision"
                    ),
                    0,
                ),
            ).where(ModelCallUsage.conversation_id == conversation.id)
        ).one()
    used_tokens = sum(
        (
            parts.system_tokens,
            parts.semantic_tokens,
            dialogue_tokens,
            historical_tool_context_tokens,
            current_tool_schema_tokens,
            parts.skill_catalog_tokens,
            parts.active_skill_tokens,
            active_tool_context_tokens,
        )
    )
    generation = 0
    if conversation:
        current = session.get(ContextGeneration, conversation.current_generation_id)
        if not current:
            raise RuntimeError("会话上下文 generation 无效")
        generation = current.generation
    return ContextBudgetPreview(
        limits=limits,
        used_tokens=used_tokens,
        system_tokens=parts.system_tokens,
        semantic_tokens=parts.semantic_tokens,
        dialogue_tokens=dialogue_tokens,
        historical_tool_context_tokens=historical_tool_context_tokens,
        tool_schema_tokens=current_tool_schema_tokens,
        skill_catalog_tokens=parts.skill_catalog_tokens,
        active_skill_tokens=parts.active_skill_tokens,
        active_tool_context_tokens=active_tool_context_tokens,
        generation=generation,
        total_input_tokens=int(total_input_tokens),
        total_cached_input_tokens=int(total_cached_input_tokens),
        agent_input_tokens=int(agent_input_tokens),
        agent_cached_input_tokens=int(agent_cached_input_tokens),
    )


def prepare_chat_context(
    session: Session,
    *,
    knowledge_scopes: tuple[KnowledgeScope, ...],
    conversation: Conversation,
    profile: ModelProfile,
    current_content: str | list[dict[str, object]],
    folder_ids: list[str],
    workspace_root: str,
    knowledge_required: bool = False,
    agent_mode: AgentMode = "default",
    workspace_paths: tuple[str, ...] = (),
    current_message_id: str | None = None,
    extra_tools: tuple[ToolSpec, ...] = (),
    project_instructions_message: str = "",
    skill_catalog_message: str = "",
    active_skill_message: str = "",
    tool_allowlist: frozenset[str] | None = None,
) -> PreparedChatContext:
    parts = _context_parts(
        session,
        knowledge_scopes,
        profile,
        conversation,
        folder_ids,
        knowledge_required=knowledge_required,
        workspace_root=workspace_root,
        agent_mode=agent_mode,
        workspace_paths=workspace_paths,
        extra_tools=extra_tools,
        project_instructions_message=project_instructions_message,
        skill_catalog_message=skill_catalog_message,
        active_skill_message=active_skill_message,
        tool_allowlist=tool_allowlist,
    )
    if active_skill_message:
        current_content = (
            [
                {"type": "text", "text": active_skill_message},
                *current_content,
            ]
            if isinstance(current_content, list)
            else f"{active_skill_message}\n\n{current_content}"
        )
    user_message = {"role": "user", "content": current_content}
    bare_limits = context_limits(
        profile,
        tools_enabled=bool(parts.registry.names),
    )
    if serialized_tokens([user_message]) > bare_limits.input_tokens:
        raise ValueError("当前消息超过模型输入上限")
    fixed_tokens = (
        serialized_tokens([*parts.system_messages, user_message]) + parts.tool_schema_tokens
    )
    limits = context_limits(
        profile,
        fixed_tokens=fixed_tokens,
        tools_enabled=bool(parts.registry.names),
    )
    settings = get_settings()
    if fixed_tokens > limits.input_tokens:
        raise ValueError("当前消息与固定上下文超过模型输入上限")
    if parts.registry.names and limits.tool_min_tokens < settings.agent_tool_min_tokens:
        raise ValueError("当前消息未给工具结果留下最小上下文空间")

    history, _ = _recent_history(
        session,
        conversation,
        current_message_id,
        supports_vision=profile.supports_vision,
        current_image_count=image_block_count(current_content),
    )
    messages = [*parts.system_messages, *history, user_message]
    actual_input = serialized_tokens(messages) + parts.tool_schema_tokens
    if actual_input + limits.tool_min_tokens > limits.input_tokens:
        raise ValueError("对话上下文超过模型输入上限")

    return PreparedChatContext(
        messages=messages,
        limits=limits,
        registry=parts.registry,
        tool_policy=parts.tool_policy,
        required_first_tool_names=parts.required_first_tool_names,
        tool_schema_tokens=parts.tool_schema_tokens,
        skill_catalog_tokens=parts.skill_catalog_tokens,
        active_skill_tokens=parts.active_skill_tokens,
    )
