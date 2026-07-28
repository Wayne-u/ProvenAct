from __future__ import annotations

import json
from sqlalchemy import select

from app.core.config import AGENT_MAX_OUTPUT_TOKENS, get_settings
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.context import serialized_tokens, stable_prefix_hash
from app.features.models.client import ModelClient
from app.features.projects.models import Project
from app.features.projects.instructions import project_instructions_message
from app.features.projects.shell_policy import ShellPolicyFileError, load_shell_policy
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.tools.web_search import network_tools
from app.features.tools.knowledge import knowledge_tools
from app.features.network.runtime import create_run_network_snapshot
from app.features.skills.matching import unique_path_skill
from app.features.skills.policy import skill_tool_allowlist
from app.features.skills.runtime import (
    SkillActivation,
    activation_system_message,
    catalog_system_message,
    snapshot_project_skills,
)
from app.features.skills.storage import load_skill_content
from app.features.skills.tools import skill_tools
from app.features.chat.context.pressure import ContextPressure, measure_chat_context_pressure
from app.features.chat.context.models import ContextFact, ContextGeneration
from app.features.chat.context.working_set import collect_working_set_evidence
from app.features.chat.runs.models import ConversationRun
from app.features.chat.context.history import (
    run_history_turn,
)
from app.features.chat.context.compaction_commit import (
    CompactionResult,
    CompactionTurn,
    ContextCompactionError,
    apply_compaction,
)
from app.features.chat.context.compaction_prompt import (
    compaction_messages,
    compaction_tool,
    parse_compaction_decision,
)
from app.features.chat.api.schemas import RunReference
from app.features.chat.scope import knowledge_tool_scopes, resolve_run_scope


MIN_COMPACTION_OUTPUT_TOKENS = 4_000
COMPACTION_SERIALIZATION_RESERVE_TOKENS = 512


def _request_context(
    session,
    conversation: Conversation,
    profile: ModelProfile,
    *,
    current_content: str,
    references: list[RunReference],
    requested_skill: str | None,
    skill_arguments: str,
) -> ContextPressure:
    resolved = resolve_run_scope(session, conversation.project_id, references)
    knowledge_scopes = knowledge_tool_scopes(resolved.snapshot, profile.id)
    project = session.get(Project, conversation.project_id)
    if not project:
        raise ContextCompactionError("项目不存在")
    try:
        shell_enabled = load_shell_policy(project).status == "valid"
    except ShellPolicyFileError:
        shell_enabled = False
    workspace_specs = tuple(chat_workspace_tools(resolved.workspace, shell_enabled=shell_enabled))
    network_specs = tuple(
        network_tools(create_run_network_snapshot(session, conversation.project_id))
    )
    catalog = snapshot_project_skills(session, conversation.project_id)
    requested = catalog.get(requested_skill) if requested_skill else None
    if requested_skill and (not requested or not requested.user_invocable):
        raise ValueError("Skill 不存在、已禁用或不允许用户调用")
    selected = requested or unique_path_skill(
        catalog,
        current_content,
        tuple(resolved.snapshot.workspace_paths),
    )
    active_skill = (
        SkillActivation(
            skill=selected,
            invocation="manual" if requested else "model",
            arguments=skill_arguments if requested else "",
        )
        if selected
        else None
    )
    skill_specs = tuple(skill_tools("", resolved.workspace))
    knowledge_specs = tuple(knowledge_tools(knowledge_scopes))
    all_tool_names = {
        spec.name
        for spec in (
            *knowledge_specs,
            *workspace_specs,
            *network_specs,
            *skill_specs,
        )
    }
    tool_allowlist = frozenset(
        skill_tool_allowlist(
            all_tool_names,
            active_skill,
            catalog,
        )
    )
    catalog_message = (
        None
        if active_skill
        else catalog_system_message(
            catalog,
            context_window=profile.context_window or 200_000,
        )
    )
    pressure = measure_chat_context_pressure(
        session,
        knowledge_scopes=knowledge_scopes,
        conversation=conversation,
        profile=profile,
        current_content=current_content,
        folder_ids=[
            folder_id for scope in knowledge_scopes for folder_id in scope.retrieval_folder_ids
        ],
        knowledge_required=resolved.snapshot.knowledge_explicit,
        workspace_paths=tuple(resolved.snapshot.workspace_paths),
        extra_tools=(*workspace_specs, *network_specs, *skill_specs),
        project_instructions_message=project_instructions_message(
            resolved.snapshot.project_instructions
        ),
        skill_catalog_message=catalog_message["content"] if catalog_message else "",
        active_skill_message=(
            activation_system_message(
                active_skill,
                load_skill_content(session, active_skill.skill.sha256),
            )["content"]
            if active_skill
            else ""
        ),
        tool_allowlist=tool_allowlist,
    )
    return pressure


def _active_turns(
    session,
    conversation: Conversation,
    generation: ContextGeneration,
) -> list[CompactionTurn]:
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
    by_id = {message.id: message for message in messages}
    runs = list(
        session.scalars(
            select(ConversationRun).where(
                ConversationRun.conversation_id == conversation.id,
                ConversationRun.branch_id == conversation.current_branch_id,
                ConversationRun.status.in_(("succeeded", "failed", "canceled")),
            )
        )
    )
    active_runs = [
        run for run in runs if run.user_message_id in by_id and run.assistant_message_id in by_id
    ]
    active_runs.sort(key=lambda run: by_id[run.user_message_id].seq)
    return [
        CompactionTurn(
            run.id,
            by_id[run.user_message_id],
            by_id[run.assistant_message_id],
            run_history_turn(
                session,
                run,
                by_id[run.user_message_id],
                by_id[run.assistant_message_id],
            ),
        )
        for run in active_runs
    ]


def compaction_watermarks(input_budget: int) -> tuple[int, int]:
    settings = get_settings()
    return (
        max(0, input_budget - settings.agent_context_compaction_trigger_reserve_tokens),
        min(
            int(input_budget * settings.agent_context_compaction_target_ratio),
            settings.agent_context_compaction_target_max_tokens,
        ),
    )


def _protected_turns(turns: list[CompactionTurn], token_budget: int) -> int:
    protected = 0
    used = 0
    for index in range(len(turns) - 1, -1, -1):
        tokens = serialized_tokens(turns[index].messages)
        if protected >= 6 or used + tokens > token_budget:
            break
        protected += 1
        used += tokens
    return min(protected, max(0, len(turns) - 1))


async def maintain_context(
    conversation_id: str,
    *,
    current_content: str,
    references: list[RunReference],
    profile_id: str | None = None,
    force: bool = False,
    requested_skill: str | None = None,
    skill_arguments: str = "",
) -> CompactionResult:
    settings = get_settings()
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        if not conversation:
            raise ContextCompactionError("对话不存在")
        profile = session.get(
            ModelProfile,
            profile_id or conversation.chat_profile_id,
        )
        if not profile or not profile.is_enabled or profile.kind != "chat":
            raise ContextCompactionError("对话模型配置无效")
        pressure = _request_context(
            session,
            conversation,
            profile,
            current_content=current_content,
            references=references,
            requested_skill=requested_skill,
            skill_arguments=skill_arguments,
        )
        generation = session.get(ContextGeneration, conversation.current_generation_id)
        if not generation:
            raise ContextCompactionError("会话上下文 generation 无效")
        trigger_tokens, target_input_tokens = compaction_watermarks(
            pressure.input_budget
        )
        if not force and pressure.input_tokens < trigger_tokens:
            return CompactionResult(
                "not_needed",
                pressure.ratio,
                pressure.ratio,
                generation.generation,
                trigger_tokens,
                target_input_tokens,
            )
        turns = _active_turns(session, conversation, generation)
        fixed_without_semantic = pressure.fixed_tokens - pressure.semantic_tokens
        tail_budget = max(
            0,
            target_input_tokens
            - fixed_without_semantic
            - MIN_COMPACTION_OUTPUT_TOKENS
            - COMPACTION_SERIALIZATION_RESERVE_TOKENS,
        )
        protected = _protected_turns(
            turns,
            min(settings.agent_context_compaction_recent_raw_tokens, tail_budget),
        )
        eligible = turns[:-protected] if protected else turns
        tail = turns[-protected:] if protected else []
        if not eligible:
            if pressure.input_tokens > pressure.input_budget:
                raise ContextCompactionError("上下文超过输入上限且没有可压缩的已完成轮次")
            return CompactionResult(
                "not_needed",
                pressure.ratio,
                pressure.ratio,
                generation.generation,
                trigger_tokens,
                target_input_tokens,
            )
        revision = conversation.context_revision
        generation_id = generation.id
        detached_profile = ModelProfile(
            id=profile.id,
            name=profile.name,
            kind=profile.kind,
            provider=profile.provider,
            base_url=profile.base_url,
            model=profile.model,
            context_window=profile.context_window,
            max_output_tokens=AGENT_MAX_OUTPUT_TOKENS,
            api_key_ref=profile.api_key_ref,
            is_enabled=profile.is_enabled,
        )
        active_fact_ids = json.loads(generation.active_fact_ids_json)
        active_facts = (
            list(session.scalars(select(ContextFact).where(ContextFact.id.in_(active_fact_ids))))
            if active_fact_ids
            else []
        )
        working_set_evidence = collect_working_set_evidence(
            session,
            [turn.run_id for turn in eligible],
        )
        messages = compaction_messages(
            generation,
            eligible,
            active_facts,
        )
        tail_tokens = serialized_tokens(
            [
                message
                for turn in tail
                for message in turn.messages
            ]
        )
        minimum_after_tokens = (
            fixed_without_semantic
            + tail_tokens
            + MIN_COMPACTION_OUTPUT_TOKENS
            + COMPACTION_SERIALIZATION_RESERVE_TOKENS
        )
        if minimum_after_tokens > target_input_tokens:
            raise ContextCompactionError(
                "固定上下文和最小语义输出无法达到 "
                f"{target_input_tokens} token 的 L3 目标"
            )
        target_output_tokens = min(
            settings.agent_context_compaction_max_output_tokens,
            target_input_tokens
            - fixed_without_semantic
            - tail_tokens
            - COMPACTION_SERIALIZATION_RESERVE_TOKENS,
        )
        if target_output_tokens < MIN_COMPACTION_OUTPUT_TOKENS:
            raise ContextCompactionError("L3 压缩输出预算低于最小语义状态要求")

    tool = compaction_tool()
    decision, usage = await ModelClient(detached_profile).tool_decision_with_usage(
        messages,
        [tool],
        max_tokens=target_output_tokens,
        thinking_effort="off",
        tool_choice="required",
    )
    try:
        output = parse_compaction_decision(decision, working_set_evidence)
    except ContextCompactionError as exc:
        raise ContextCompactionError(
            f"{exc}（finish_reason={usage.get('finish_reason', '')}, "
            f"output_tokens={int(usage.get('output_tokens', 0) or 0)}）"
        ) from exc

    def measure_after(session, conversation, measured_profile):
        return _request_context(
            session,
            conversation,
            measured_profile,
            current_content=current_content,
            references=references,
            requested_skill=requested_skill,
            skill_arguments=skill_arguments,
        )

    return apply_compaction(
        conversation_id,
        revision=revision,
        generation_id=generation_id,
        eligible=eligible,
        tail=tail,
        output=output,
        profile=detached_profile,
        pressure=pressure,
        trigger_tokens=trigger_tokens,
        target_input_tokens=target_input_tokens,
        reason="manual" if force else "pressure",
        usage=usage,
        prefix_hash=stable_prefix_hash(messages, [tool]),
        measure_after=measure_after,
    )
