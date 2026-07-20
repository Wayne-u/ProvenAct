from __future__ import annotations

import json

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.persistence.models import Conversation, Message, ModelProfile, utcnow
from app.features.projects.locking import claim_project_write
from app.features.projects.shell_policy import (
    ShellPolicyFileError,
    canonical_policy_json,
    load_shell_policy,
)
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.chat.context.budget import prepare_chat_context
from app.features.chat.context.memory import RunHandoff
from app.features.chat.context.models import ContextGeneration
from app.features.chat.runs.models import ConversationRun
from app.features.chat.api.schemas import RunCreate
from app.features.chat.scope import ScopeError, knowledge_tool_scopes, reference_snapshots, resolve_run_scope
from app.features.chat.runs.events import add_event


def _profile(session: Session, conversation: Conversation, profile_id: str | None) -> ModelProfile:
    profile = session.get(
        ModelProfile,
        profile_id or conversation.chat_profile_id,
    )
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise ValueError("对话模型配置无效")
    return profile


def create_conversation_run(
    session: Session,
    conversation: Conversation,
    body: RunCreate,
) -> ConversationRun:
    project = claim_project_write(session, conversation.project_id)
    if not project:
        raise ScopeError(404, "project_not_found", "项目不存在")
    if project.archived_at is not None:
        raise ScopeError(409, "project_archived", "项目已归档，请先恢复")
    branch_id = conversation.current_branch_id
    generation_id = conversation.current_generation_id
    context_revision = conversation.context_revision
    next_seq = conversation.next_message_seq
    if not branch_id or not generation_id:
        raise RuntimeError("会话上下文尚未初始化")
    profile = _profile(session, conversation, body.chat_profile_id)
    resolved = resolve_run_scope(session, conversation.project_id, body.references)
    shell_policy = None
    try:
        shell_policy = load_shell_policy(project)
    except ShellPolicyFileError:
        pass
    snapshot = resolved.snapshot
    knowledge_scopes = knowledge_tool_scopes(snapshot, profile.id)
    prepare_chat_context(
        session,
        knowledge_scopes=knowledge_scopes,
        conversation=conversation,
        profile=profile,
        current_content=body.content,
        thinking_effort=body.thinking_effort,
        folder_ids=[
            folder_id for scope in knowledge_scopes for folder_id in scope.retrieval_folder_ids
        ],
        knowledge_required=snapshot.knowledge_explicit,
        workspace_paths=tuple(snapshot.workspace_paths),
        extra_tools=tuple(
            chat_workspace_tools(
                resolved.workspace,
                shell_enabled=bool(shell_policy and shell_policy.status == "valid"),
            )
        ),
    )

    references_json = json.dumps(
        reference_snapshots(snapshot),
        ensure_ascii=False,
    )
    user_message = Message(
        conversation_id=conversation.id,
        branch_id=branch_id,
        seq=next_seq,
        role="user",
        content=body.content,
        references_json=references_json,
    )
    assistant = Message(
        conversation_id=conversation.id,
        branch_id=branch_id,
        seq=next_seq + 1,
        role="assistant",
        content="",
        model_label=f"{profile.name} · {profile.model}",
        status="queued",
    )
    session.add_all([user_message, assistant])
    session.flush()
    settings = get_settings()
    inherited_memory = {}
    previous_run = (
        session.get(ConversationRun, conversation.active_head_run_id)
        if conversation.active_head_run_id
        else None
    )
    if previous_run:
        if previous_run.branch_id != branch_id:
            raise RuntimeError("当前分支 Head Run 与会话分支不一致")
        previous_handoff = RunHandoff.model_validate_json(
            previous_run.context_handoff_json
        )
        if previous_handoff.source_group_seq != previous_run.context_handoff_group_seq:
            raise RuntimeError("Head Run 的 Handoff 边界不一致")
        inherited_memory = {
            "context_handoff_json": previous_run.context_handoff_json,
            "context_handoff_tokens": previous_run.context_handoff_tokens,
            "context_handoff_group_seq": previous_run.context_handoff_group_seq,
        }
    run = ConversationRun(
        conversation_id=conversation.id,
        branch_id=branch_id,
        generation_id=generation_id,
        user_message_id=user_message.id,
        assistant_message_id=assistant.id,
        model_profile_id=profile.id,
        thinking_effort=body.thinking_effort,
        scope_json=snapshot.model_dump_json(),
        workspace_root=str(resolved.workspace.root),
        shell_policy_json=(
            canonical_policy_json(shell_policy.policy)
            if shell_policy and shell_policy.status == "valid" and shell_policy.policy
            else ""
        ),
        shell_policy_hash=shell_policy.policy_hash if shell_policy else "",
        max_tool_calls=settings.chat_tool_max_calls,
        **inherited_memory,
    )
    session.add(run)
    session.flush()
    add_event(session, run.id, "accepted", "运行已创建", status="queued")
    conversation.chat_profile_id = profile.id
    conversation.thinking_enabled = body.thinking_effort != "off"
    if body.thinking_effort != "off":
        conversation.thinking_effort = body.thinking_effort
    if conversation.title == "新对话":
        conversation.title = " ".join(body.content.split())[:32]
    conversation.updated_at = utcnow()
    generation = session.get(ContextGeneration, generation_id)
    if not generation or generation.branch_id != branch_id:
        raise RuntimeError("当前上下文 generation 无效")
    raw_tail_ids = json.loads(generation.raw_tail_message_ids_json)
    generation.raw_tail_message_ids_json = json.dumps(
        [*raw_tail_ids, user_message.id, assistant.id]
    )
    session.flush()
    revision_update = session.execute(
        update(Conversation)
        .where(
            Conversation.id == conversation.id,
            Conversation.current_branch_id == branch_id,
            Conversation.current_generation_id == generation_id,
            Conversation.context_revision == context_revision,
            Conversation.next_message_seq == next_seq,
        )
        .values(
            context_revision=context_revision + 1,
            next_message_seq=next_seq + 2,
            active_head_run_id=run.id,
        )
        .execution_options(synchronize_session=False)
    )
    if revision_update.rowcount != 1:
        raise ScopeError(
            409,
            "conversation_context_changed",
            "对话上下文在创建运行期间已更新，请重新发送",
        )
    return run
