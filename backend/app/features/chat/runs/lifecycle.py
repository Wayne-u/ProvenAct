from __future__ import annotations

import json

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.features.chat.api.schemas import RunCreate
from app.features.chat.context.budget import prepare_chat_context
from app.features.chat.context.models import ContextGeneration
from app.features.chat.attachments import (
    StagedAttachment,
    StoredAttachment,
    clone_attachments,
    clone_stored_attachments,
    persist_staged,
    prompt_content,
)
from app.features.chat.scope import (
    ScopeError,
    knowledge_tool_scopes,
    reference_snapshots,
    resolve_run_scope,
)
from app.features.projects.locking import claim_project_write
from app.features.projects.instructions import project_instructions_message
from app.features.projects.models import Project
from app.features.projects.shell_policy import (
    ShellPolicyFileError,
    canonical_policy_json,
    load_shell_policy,
)
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.tools.web_search import network_tools
from app.features.network.runtime import create_run_network_snapshot
from app.features.tools.knowledge import knowledge_tools
from app.features.skills.policy import skill_tool_allowlist
from app.features.skills.matching import unique_path_skill
from app.features.skills.runtime import (
    SkillActivation,
    activation_system_message,
    catalog_system_message,
    snapshot_project_skills,
)
from app.features.skills.tools import skill_tools
from app.features.skills.storage import load_skill_content
from app.persistence.database import SessionLocal
from app.persistence.models import Conversation, Message, ModelProfile, uid, utcnow
from app.runtime.tools.artifacts import delete_run_artifacts
from app.runtime.tools.prompt_lineage import tool_schema_hash
from app.runtime.tools.contracts import TOOL_PROTOCOL_VERSION

from .models import ConversationRun, RunEvent, ToolApproval, ToolExecution, WorkspacePatch


INTERRUPTED_MUTATION_ERROR = (
    "服务在修改型工具运行期间中断，工具结果无法确认；为避免重复副作用，未自动重试"
)
INVALID_CHECKPOINT_ERROR = "服务重启时检测到损坏的工具检查点，未自动恢复"


def claim_run_project_write(session: Session, run_id: str) -> bool:
    project_ids = (
        select(Conversation.project_id)
        .join(ConversationRun, ConversationRun.conversation_id == Conversation.id)
        .where(ConversationRun.id == run_id)
    )
    claimed = session.execute(
        update(Project)
        .where(Project.id.in_(project_ids), Project.archived_at.is_(None))
        .values(updated_at=Project.updated_at)
    )
    return claimed.rowcount == 1


def _profile(session: Session, conversation: Conversation, profile_id: str | None) -> ModelProfile:
    profile = session.get(ModelProfile, profile_id or conversation.chat_profile_id)
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise ValueError("对话模型配置无效")
    return profile


def append_run_messages(
    session: Session,
    conversation: Conversation,
    run: ConversationRun,
    user_message: Message,
    assistant_message: Message,
    *,
    context_revision: int,
    next_seq: int,
) -> None:
    generation = session.get(ContextGeneration, run.generation_id)
    if not generation or generation.branch_id != run.branch_id:
        raise RuntimeError("当前上下文 generation 无效")
    raw_tail_ids = json.loads(generation.raw_tail_message_ids_json)
    generation.raw_tail_message_ids_json = json.dumps(
        [*raw_tail_ids, user_message.id, assistant_message.id]
    )
    session.flush()
    revision_update = session.execute(
        update(Conversation)
        .where(
            Conversation.id == conversation.id,
            Conversation.current_branch_id == run.branch_id,
            Conversation.current_generation_id == run.generation_id,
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


def create_conversation_run(
    session: Session,
    conversation: Conversation,
    body: RunCreate,
    staged_attachments: list[StagedAttachment] | None = None,
    attachment_source_message_id: str | None = None,
    stored_attachments: list[StoredAttachment] | None = None,
    persist_configuration: bool = True,
) -> ConversationRun:
    if conversation.archived_at is not None:
        raise ScopeError(409, "conversation_archived", "对话已归档，请先恢复")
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
    permission_mode = body.permission_mode or conversation.permission_mode
    agent_mode = body.agent_mode or conversation.agent_mode
    resolved = resolve_run_scope(session, conversation.project_id, body.references)
    try:
        shell_policy = load_shell_policy(project)
    except ShellPolicyFileError:
        shell_policy = None
    snapshot = resolved.snapshot
    knowledge_scopes = knowledge_tool_scopes(snapshot, profile.id)
    skill_catalog = snapshot_project_skills(session, conversation.project_id)
    network_snapshot = create_run_network_snapshot(session, conversation.project_id)
    requested_skill = skill_catalog.get(body.requested_skill) if body.requested_skill else None
    if body.requested_skill and (not requested_skill or not requested_skill.user_invocable):
        raise ValueError("Skill 不存在、已禁用或不允许用户调用")
    selected_skill = requested_skill or unique_path_skill(
        skill_catalog,
        body.content,
        tuple(snapshot.workspace_paths),
    )
    active_skill = (
        SkillActivation(
            skill=selected_skill,
            invocation="manual" if requested_skill else "model",
            arguments=body.skill_arguments if requested_skill else "",
        )
        if selected_skill
        else None
    )
    catalog_message = catalog_system_message(
        skill_catalog,
        context_window=profile.context_window or 200_000,
    )
    available_skill_tools = skill_tools("", resolved.workspace)
    workspace_tools = chat_workspace_tools(
        resolved.workspace,
    )
    network_specs = network_tools(network_snapshot)
    tool_allowlist = frozenset(
        skill_tool_allowlist(
            {
                spec.name
                for spec in (
                    *knowledge_tools(knowledge_scopes),
                    *workspace_tools,
                    *network_specs,
                    *available_skill_tools,
                )
            },
            active_skill,
            skill_catalog,
        )
    )
    references_json = json.dumps(reference_snapshots(snapshot), ensure_ascii=False)
    user_message = Message(
        conversation_id=conversation.id,
        branch_id=branch_id,
        seq=next_seq,
        role="user",
        content=body.content,
        references_json=references_json,
    )
    session.add(user_message)
    session.flush()
    attachments = persist_staged(
        session,
        user_message.id,
        staged_attachments or [],
    )
    if attachment_source_message_id:
        attachments.extend(
            clone_attachments(
                session,
                attachment_source_message_id,
                user_message.id,
            )
        )
    if stored_attachments:
        attachments.extend(
            clone_stored_attachments(session, stored_attachments, user_message.id)
        )
    run_id = uid()
    prepared_context = prepare_chat_context(
        session,
        knowledge_scopes=knowledge_scopes,
        conversation=conversation,
        profile=profile,
        current_content=prompt_content(
            body.content,
            attachments,
            run_id=run_id,
            supports_vision=profile.supports_vision,
        ),
        agent_mode=agent_mode,
        folder_ids=[
            folder_id for scope in knowledge_scopes for folder_id in scope.retrieval_folder_ids
        ],
        knowledge_required=snapshot.knowledge_explicit,
        workspace_paths=tuple(snapshot.workspace_paths),
        extra_tools=tuple(
            [
                *workspace_tools,
                *network_specs,
                *available_skill_tools,
            ]
        ),
        project_instructions_message=project_instructions_message(snapshot.project_instructions),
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
    assistant = Message(
        conversation_id=conversation.id,
        branch_id=branch_id,
        seq=next_seq + 1,
        role="assistant",
        content="",
        model_label=f"{profile.name} · {profile.model}",
        status="queued",
    )
    session.add(assistant)
    session.flush()
    settings = get_settings()
    run = ConversationRun(
        id=run_id,
        conversation_id=conversation.id,
        branch_id=branch_id,
        generation_id=generation_id,
        initial_generation_id=generation_id,
        user_message_id=user_message.id,
        assistant_message_id=assistant.id,
        model_profile_id=profile.id,
        thinking_effort=body.thinking_effort,
        permission_mode=permission_mode,
        agent_mode=agent_mode,
        scope_json=snapshot.model_dump_json(),
        workspace_root=str(resolved.workspace.root),
        shell_policy_json=(
            canonical_policy_json(shell_policy.policy)
            if shell_policy and shell_policy.status == "valid" and shell_policy.policy
            else ""
        ),
        shell_policy_hash=shell_policy.policy_hash if shell_policy else "",
        network_provider=(
            network_snapshot.search_provider if network_snapshot.search_available else ""
        ),
        network_snapshot_json=network_snapshot.model_dump_json(),
        network_policy_hash=network_snapshot.policy_hash,
        tool_schema_tokens=prepared_context.tool_schema_tokens,
        tool_schema_hash=tool_schema_hash(prepared_context.registry.definitions()),
        tool_protocol_version=TOOL_PROTOCOL_VERSION,
        skill_catalog_json=skill_catalog.model_dump_json(),
        skill_catalog_tokens=prepared_context.skill_catalog_tokens,
        active_skill_json=active_skill.model_dump_json() if active_skill else "{}",
        active_skill_tokens=prepared_context.active_skill_tokens,
        max_tool_calls=settings.agent_tool_max_calls,
    )
    session.add(run)
    session.flush()
    from .events import add_event

    add_event(session, run.id, "accepted", "运行已创建", status="queued")
    if snapshot.project_instructions:
        add_event(
            session,
            run.id,
            "project_instructions_loaded",
            snapshot.project_instructions.path,
            fields=[
                {"label": "SHA-256", "value": snapshot.project_instructions.sha256},
                {
                    "label": "字节数",
                    "value": str(snapshot.project_instructions.byte_count),
                },
            ],
        )
    if active_skill:
        add_event(
            session,
            run.id,
            "skill_activated",
            active_skill.skill.name,
            fields=[
                {"label": "来源", "value": active_skill.skill.source},
                {"label": "调用方式", "value": active_skill.invocation},
            ],
        )
    if persist_configuration:
        conversation.chat_profile_id = profile.id
        conversation.thinking_enabled = body.thinking_effort != "off"
        if body.thinking_effort != "off":
            conversation.thinking_effort = body.thinking_effort
        conversation.permission_mode = permission_mode
    if conversation.title == "新对话":
        conversation.title = " ".join(body.content.split())[:32] or (
            attachments[0].display_name[:32] if attachments else "附件消息"
        )
    conversation.updated_at = utcnow()
    append_run_messages(
        session,
        conversation,
        run,
        user_message,
        assistant,
        context_revision=context_revision,
        next_seq=next_seq,
    )
    return run


def mark_run_canceled(
    session: Session,
    run: ConversationRun,
    assistant: Message | None = None,
) -> None:
    from .events import add_event

    if run.status == "canceled":
        return
    now = utcnow()
    run.status = "canceled"
    run.stage = "canceled"
    run.current_activity = "已取消"
    run.finished_at = now
    run.tool_checkpoint_json = "{}"
    session.execute(
        update(ToolApproval)
        .where(ToolApproval.run_id == run.id, ToolApproval.status == "pending")
        .values(status="canceled", decided_at=now)
    )
    session.execute(
        update(ToolExecution)
        .where(
            ToolExecution.run_id == run.id,
            ToolExecution.status.in_({"planned", "running"}),
        )
        .values(status="canceled", error="运行已取消", finished_at=now)
    )
    if assistant:
        assistant.status = "canceled"
        assistant.error = None
    add_event(session, run.id, "done", "运行已取消", status="canceled")


def finish_run_cancellation(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run:
            return
        assistant = session.get(Message, run.assistant_message_id)
        mark_run_canceled(session, run, assistant)
        session.commit()


def request_run_cancellation(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status in {"canceled", "succeeded", "failed"}:
            return
        run.status = "canceling"
        run.current_activity = "正在取消"
        session.commit()


def mark_run_failed(
    session: Session,
    run: ConversationRun,
    assistant: Message | None,
    detail: str,
) -> None:
    from .events import add_event

    now = utcnow()
    run.status = "failed"
    run.stage = "failed"
    run.current_activity = "运行失败"
    run.error = detail
    run.finished_at = now
    run.tool_checkpoint_json = "{}"
    session.execute(
        update(ToolApproval)
        .where(ToolApproval.run_id == run.id, ToolApproval.status == "pending")
        .values(status="canceled", decided_at=now)
    )
    session.execute(
        update(ToolExecution)
        .where(
            ToolExecution.run_id == run.id,
            ToolExecution.status.in_({"planned", "running"}),
        )
        .values(status="error", error=detail, finished_at=now)
    )
    if assistant:
        assistant.status = "failed"
        assistant.error = detail
    add_event(session, run.id, "error", "运行失败", status="failed", detail=detail)


def fail_run(run_id: str, error: Exception) -> None:
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id) if run else None
        if not run or run.status == "canceled":
            return
        if run.status == "canceling":
            mark_run_canceled(session, run, assistant)
        else:
            mark_run_failed(session, run, assistant, str(error))
        session.commit()


def _checkpoint_state(checkpoint_json: str) -> tuple[bool, set[str]]:
    checkpoint = json.loads(checkpoint_json or "{}")
    if not checkpoint:
        return False, set()
    if not isinstance(checkpoint, dict):
        raise ValueError("聊天工具检查点不是 JSON 对象")
    state = checkpoint.get("state")
    if not isinstance(state, dict) or not isinstance(state.get("groups"), list):
        raise ValueError("聊天工具检查点缺少有效 groups")
    completed: set[str] = set()
    for group in state["groups"]:
        if not isinstance(group, dict):
            raise ValueError("聊天工具检查点包含无效 group")
        assistant = group.get("assistant")
        results = group.get("results")
        if not isinstance(assistant, dict) or not isinstance(results, list):
            raise ValueError("聊天工具检查点包含不完整 group")
        tool_calls = assistant.get("tool_calls")
        if not isinstance(tool_calls, list) or not all(
            isinstance(item, dict) for item in tool_calls
        ):
            raise ValueError("聊天工具检查点包含无效 tool_calls")
        if not all(isinstance(item, dict) for item in results):
            raise ValueError("聊天工具检查点包含无效 results")
        expected = {str(item.get("id") or "") for item in tool_calls}
        actual = {str(item.get("tool_call_id") or "") for item in results}
        if not expected or "" in expected or expected != actual:
            raise ValueError("聊天工具检查点 group 的调用结果不完整")
        completed.update(expected)
    return True, completed


def _prepare_read_only_replay(
    session: Session,
    run: ConversationRun,
    executions: list[ToolExecution],
    has_checkpoint: bool,
    checkpoint_call_ids: set[str],
) -> None:
    if has_checkpoint:
        replayed_ids = [item.id for item in executions if item.call_id not in checkpoint_call_ids]
        if replayed_ids:
            session.execute(delete(RunEvent).where(RunEvent.tool_execution_id.in_(replayed_ids)))
            session.execute(delete(ToolExecution).where(ToolExecution.id.in_(replayed_ids)))
    else:
        session.execute(delete(RunEvent).where(RunEvent.run_id == run.id))
        session.execute(delete(ToolExecution).where(ToolExecution.run_id == run.id))
        run.tool_calls_used = 0
        run.started_at = None
    run.status = "queued"
    run.stage = "queued"
    run.current_activity = (
        "服务重启后从只读检查点恢复" if has_checkpoint else "服务重启后重新执行只读运行"
    )
    assistant = session.get(Message, run.assistant_message_id)
    if assistant:
        assistant.status = "queued"
        assistant.content = ""
        assistant.citations_json = "[]"


def recover_interrupted_chat_runs(session: Session) -> None:
    runs = list(session.scalars(select(ConversationRun).where(ConversationRun.status == "running")))
    for run in runs:
        try:
            has_checkpoint, checkpoint_call_ids = _checkpoint_state(run.tool_checkpoint_json)
        except ValueError as exc:
            assistant = session.get(Message, run.assistant_message_id)
            mark_run_failed(session, run, assistant, f"{INVALID_CHECKPOINT_ERROR}：{exc}")
            continue
        executions = list(
            session.scalars(select(ToolExecution).where(ToolExecution.run_id == run.id))
        )
        if any(
            item.effect != "read_only"
            and item.side_effect_started
            and not (item.status == "completed" and item.call_id in checkpoint_call_ids)
            for item in executions
        ):
            assistant = session.get(Message, run.assistant_message_id)
            mark_run_failed(session, run, assistant, INTERRUPTED_MUTATION_ERROR)
            continue
        _prepare_read_only_replay(
            session,
            run,
            executions,
            has_checkpoint,
            checkpoint_call_ids,
        )
    waiting_runs = list(
        session.scalars(select(ConversationRun).where(ConversationRun.status == "waiting_task"))
    )
    for run in waiting_runs:
        run.status = "queued"
        run.stage = "queued"
        run.current_activity = "服务重启后恢复等待中的运行"


def recover_canceling_runs(session: Session) -> None:
    runs = list(
        session.scalars(select(ConversationRun).where(ConversationRun.status == "canceling"))
    )
    for run in runs:
        assistant = session.get(Message, run.assistant_message_id)
        mark_run_canceled(session, run, assistant)


def delete_conversation_runs(session: Session, conversation_ids: list[str]) -> None:
    run_ids = list(
        session.scalars(
            select(ConversationRun.id).where(ConversationRun.conversation_id.in_(conversation_ids))
        )
    )
    if not run_ids:
        return
    delete_run_artifacts(run_ids)
    session.execute(delete(RunEvent).where(RunEvent.run_id.in_(run_ids)))
    session.execute(delete(WorkspacePatch).where(WorkspacePatch.run_id.in_(run_ids)))
    session.execute(delete(ToolExecution).where(ToolExecution.run_id.in_(run_ids)))
    session.execute(delete(ToolApproval).where(ToolApproval.run_id.in_(run_ids)))
    session.execute(delete(ConversationRun).where(ConversationRun.id.in_(run_ids)))
