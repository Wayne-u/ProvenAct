import json

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, delete, select
from sqlalchemy.orm import Session

from app.persistence.database import get_session
from app.persistence.models import (
    Conversation,
    Message,
    ModelProfile,
    utcnow,
)
from app.features.projects.models import Project
from app.features.projects.instructions import project_instructions_message
from app.features.projects.locking import claim_project_write
from app.features.chat.runs.models import (
    ACTIVE_RUN_STATUSES,
    ConversationPermissionGrant,
    ConversationRun,
    RunEvent,
)
from app.features.chat.context.store import (
    current_generation,
    delete_conversation_context,
    initialize_conversation_context,
    reset_conversation_context,
)
from app.features.chat.context.state import ContextState
from app.features.chat.context.compaction import compaction_watermarks, maintain_context
from app.features.chat.context.compaction_commit import (
    ContextCompactionConflict,
    ContextCompactionError,
)
from app.features.chat.context.budget import preview_chat_context
from app.features.chat.citations import mark_deleted_references, mark_deleted_sources
from app.features.tools.workspace_tools import chat_workspace_tools
from app.features.tools.web_search import network_tools
from app.features.network.runtime import (
    create_run_network_snapshot,
    parse_run_network_snapshot,
)
from app.features.tools.knowledge import knowledge_tools
from app.features.skills.policy import skill_tool_allowlist
from app.features.skills.runtime import (
    SkillActivation,
    SkillCatalogSnapshot,
    activation_system_message,
    catalog_system_message,
    read_project_skill_material,
)
from app.features.skills.storage import load_skill_content
from app.features.skills.tools import skill_tools
from app.features.chat.attachments import (
    cleanup_unreferenced_blobs,
    conversation_storage_keys,
)
from app.features.chat.api.schemas import (
    ConversationCreate,
    ConversationContextStateRead,
    ContextCompactRead,
    ContextBudgetRead,
    ContextPreviewCreate,
    ConversationRead,
    ConversationUpdate,
    AppliedGuidanceRead,
    MessageRead,
)
from app.features.chat.scope import (
    RunScopeSnapshot,
    ScopeError,
    knowledge_tool_scopes,
    public_scope_snapshot,
    resolve_run_scope,
)
from app.features.chat.runs.cleanup import delete_conversation_runs

router = APIRouter(tags=["conversations"])


def _default_chat_profile(session: Session) -> ModelProfile | None:
    return session.scalar(
        select(ModelProfile).where(
            ModelProfile.kind == "chat",
            ModelProfile.is_enabled.is_(True),
            ModelProfile.is_default.is_(True),
        )
    )


def _ensure_no_active_run(session: Session, conversation_id: str) -> None:
    active = session.scalar(
        select(ConversationRun.id).where(
            ConversationRun.conversation_id == conversation_id,
            ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
        )
    )
    if active:
        raise HTTPException(409, "请先取消当前会话中的运行")


def _active_conversation(session: Session, conversation_id: str) -> Conversation:
    conversation = session.scalar(
        select(Conversation)
        .join(Project)
        .where(
            Conversation.id == conversation_id,
            Project.archived_at.is_(None),
            Conversation.archived_at.is_(None),
        )
    )
    if not conversation:
        raise HTTPException(404, "对话不存在或项目已归档")
    return conversation


@router.post(
    "/projects/{project_id}/conversations",
    response_model=ConversationRead,
    status_code=201,
)
def create_conversation(
    project_id: str,
    body: ConversationCreate,
    session: Session = Depends(get_session),
):
    project = claim_project_write(session, project_id)
    if not project:
        raise HTTPException(404, "项目不存在")
    if project.archived_at is not None:
        raise HTTPException(409, "项目已归档，请先恢复")
    try:
        resolve_run_scope(session, project_id, [])
    except ScopeError as exc:
        raise HTTPException(
            exc.status_code,
            {"code": exc.code, "message": str(exc)},
        ) from exc
    profile = (
        session.get(ModelProfile, body.chat_profile_id)
        if body.chat_profile_id
        else _default_chat_profile(session)
    )
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise HTTPException(422, "对话模型配置无效")
    conversation = Conversation(
        project_id=project_id,
        **body.model_dump(exclude={"chat_profile_id"}),
    )
    conversation.chat_profile_id = profile.id
    session.add(conversation)
    session.flush()
    initialize_conversation_context(session, conversation)
    session.commit()
    return conversation


@router.get("/conversations", response_model=list[ConversationRead])
def list_conversations(
    project_id: str | None = None,
    archived: bool = Query(default=False),
    session: Session = Depends(get_session),
):
    archive_condition = (
        Conversation.archived_at.is_not(None)
        if archived
        else Conversation.archived_at.is_(None)
    )
    query = (
        select(Conversation, ConversationRun.status)
        .join(Project)
        .outerjoin(
            ConversationRun,
            and_(
                ConversationRun.conversation_id == Conversation.id,
                ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
            ),
        )
        .where(Project.archived_at.is_(None), archive_condition)
    )
    if project_id:
        query = query.where(Conversation.project_id == project_id)
    return [
        ConversationRead.model_validate(conversation).model_copy(
            update={"active_run_status": active_run_status}
        )
        for conversation, active_run_status in session.execute(
            query.order_by(Conversation.updated_at.desc())
        )
    ]


@router.post(
    "/projects/{project_id}/context-preview",
    response_model=ContextBudgetRead,
)
def get_context_preview(
    project_id: str,
    body: ContextPreviewCreate,
    session: Session = Depends(get_session),
):
    profile = session.get(ModelProfile, body.profile_id)
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise HTTPException(422, "对话模型配置无效")
    conversation = session.get(Conversation, body.conversation_id) if body.conversation_id else None
    if body.conversation_id and (not conversation or conversation.project_id != project_id):
        raise HTTPException(404, "对话不存在")
    try:
        resolved = resolve_run_scope(session, project_id, body.references)
        knowledge_scopes = knowledge_tool_scopes(resolved.snapshot, profile.id)
        folder_ids = [
            folder_id for scope in knowledge_scopes for folder_id in scope.retrieval_folder_ids
        ]
        project = session.get(Project, project_id)
        if not project:
            raise ScopeError(404, "project_not_found", "项目不存在")
        active_run = (
            session.scalar(
                select(ConversationRun).where(
                    ConversationRun.conversation_id == conversation.id,
                    ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
                )
            )
            if conversation
            else None
        )
        instruction_scope = (
            RunScopeSnapshot.model_validate_json(active_run.scope_json)
            if active_run
            else resolved.snapshot
        )
        skill_catalog = (
            SkillCatalogSnapshot.model_validate_json(active_run.skill_catalog_json)
            if active_run
            else read_project_skill_material(session, project_id).catalog
        )
        active_skill = (
            SkillActivation.model_validate_json(active_run.active_skill_json)
            if active_run and active_run.active_skill_json != "{}"
            else None
        )
        network_snapshot = (
            parse_run_network_snapshot(active_run.network_snapshot_json)
            if active_run
            else create_run_network_snapshot(session, project_id)
        )
        catalog_message = (
            None
            if active_run is not None and active_run.skill_catalog_tokens == 0
            else catalog_system_message(
                skill_catalog,
                context_window=profile.context_window or 200_000,
            )
        )
        extra_tools = [
            *chat_workspace_tools(
                resolved.workspace,
                supports_vision=profile.supports_vision,
            ),
            *network_tools(network_snapshot),
            *skill_tools(active_run.id if active_run else "", resolved.workspace),
        ]
        tool_allowlist = frozenset(
            skill_tool_allowlist(
                {
                    spec.name
                    for spec in (*knowledge_tools(knowledge_scopes), *extra_tools)
                },
                skill_catalog,
            )
        )
        preview = preview_chat_context(
            session,
            knowledge_scopes=knowledge_scopes,
            conversation=conversation,
            profile=profile,
            folder_ids=folder_ids,
            workspace_root=(
                active_run.workspace_root if active_run else str(resolved.workspace.root)
            ),
            knowledge_required=resolved.snapshot.knowledge_explicit,
            agent_mode=(
                active_run.agent_mode
                if active_run
                else (conversation.agent_mode if conversation else "default")
            ),
            workspace_paths=tuple(resolved.snapshot.workspace_paths),
            extra_tools=tuple(extra_tools),
            project_instructions_message=project_instructions_message(
                instruction_scope.project_instructions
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
            tool_schema_tokens_override=(
                active_run.tool_schema_tokens if active_run else None
            ),
        )
    except ScopeError as exc:
        raise HTTPException(
            exc.status_code,
            {"code": exc.code, "message": str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    limits = preview.limits
    trigger_tokens, target_tokens = compaction_watermarks(limits.input_tokens)
    model_visible_tokens = (
        active_run.context_used_tokens
        if active_run and active_run.context_used_tokens > 0
        else preview.used_tokens
    )
    return ContextBudgetRead(
        context_window=limits.context_window,
        input_limit=limits.input_tokens,
        used_tokens=preview.used_tokens,
        model_visible_tokens=model_visible_tokens,
        remaining_tokens=limits.input_tokens - model_visible_tokens,
        active_run_id=active_run.id if active_run else None,
        generation_id=(
            active_run.generation_id
            if active_run
            else (conversation.current_generation_id if conversation else None)
        ),
        context_epoch=active_run.context_epoch if active_run else 0,
        compaction_trigger_tokens=trigger_tokens,
        compaction_target_tokens=target_tokens,
        compaction_trigger_ratio=round(trigger_tokens / limits.input_tokens * 100, 2),
        compaction_target_ratio=round(target_tokens / limits.input_tokens * 100, 2),
        system_tokens=preview.system_tokens,
        semantic_tokens=preview.semantic_tokens,
        dialogue_tokens=preview.dialogue_tokens,
        historical_tool_context_tokens=preview.historical_tool_context_tokens,
        tool_schema_tokens=preview.tool_schema_tokens,
        skill_catalog_tokens=preview.skill_catalog_tokens,
        active_skill_tokens=preview.active_skill_tokens,
        active_tool_context_tokens=preview.active_tool_context_tokens,
        tool_min_tokens=limits.tool_min_tokens,
        output_tokens=limits.output_tokens,
        safety_tokens=limits.safety_tokens,
        generation=preview.generation,
        total_input_tokens=preview.total_input_tokens,
        total_cached_input_tokens=preview.total_cached_input_tokens,
        agent_input_tokens=preview.agent_input_tokens,
        agent_cached_input_tokens=preview.agent_cached_input_tokens,
        scope=public_scope_snapshot(
            resolved.snapshot.model_copy(
                update={
                    "project_instructions": instruction_scope.project_instructions,
                }
            )
        ),
    )


@router.get(
    "/conversations/{conversation_id}/context-state",
    response_model=ConversationContextStateRead,
)
def get_conversation_context_state(
    conversation_id: str,
    session: Session = Depends(get_session),
):
    conversation = _active_conversation(session, conversation_id)
    generation = current_generation(session, conversation)
    return ConversationContextStateRead(
        generation=generation.generation,
        compacted_through_seq=generation.compacted_through_seq,
        state=ContextState.model_validate_json(generation.current_state_json),
        created_at=generation.created_at,
    )


@router.post(
    "/conversations/{conversation_id}/compact",
    response_model=ContextCompactRead,
)
async def compact_conversation(
    conversation_id: str,
    session: Session = Depends(get_session),
):
    conversation = _active_conversation(session, conversation_id)
    _ensure_no_active_run(session, conversation_id)
    try:
        result = await maintain_context(
            conversation.id,
            current_content="",
            references=[],
            force=True,
        )
    except ContextCompactionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ContextCompactionError as exc:
        raise HTTPException(502, str(exc)) from exc
    return ContextCompactRead(
        status=result.status,
        before_ratio=result.before_ratio,
        after_ratio=result.after_ratio,
        generation=result.generation,
        trigger_tokens=result.trigger_tokens,
        target_tokens=result.target_tokens,
    )


@router.patch("/conversations/{conversation_id}", response_model=ConversationRead)
def update_conversation(
    conversation_id: str,
    body: ConversationUpdate,
    session: Session = Depends(get_session),
):
    conversation = _active_conversation(session, conversation_id)
    changes = body.model_dump(exclude_unset=True)
    if (
        "agent_mode" in changes
        and changes["agent_mode"] != conversation.agent_mode
    ):
        _ensure_no_active_run(session, conversation_id)
    if "chat_profile_id" in changes:
        profile = session.get(ModelProfile, changes["chat_profile_id"])
        if not profile or profile.kind != "chat" or not profile.is_enabled:
            raise HTTPException(422, "对话模型配置无效")
    for key, value in changes.items():
        setattr(conversation, key, value)
    conversation.updated_at = utcnow()
    session.commit()
    return conversation


@router.delete("/conversations/{conversation_id}/messages", status_code=204)
def clear_conversation(conversation_id: str, session: Session = Depends(get_session)):
    from app.features.chat.followups.models import ConversationFollowUp

    conversation = _active_conversation(session, conversation_id)
    _ensure_no_active_run(session, conversation_id)
    storage_keys = conversation_storage_keys(session, [conversation_id])
    delete_conversation_runs(session, [conversation_id])
    session.execute(
        delete(ConversationFollowUp).where(
            ConversationFollowUp.conversation_id == conversation_id
        )
    )
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    reset_conversation_context(session, conversation)
    conversation.updated_at = utcnow()
    session.commit()
    cleanup_unreferenced_blobs(session, storage_keys)


@router.post("/conversations/{conversation_id}/archive", response_model=ConversationRead)
def archive_conversation(conversation_id: str, session: Session = Depends(get_session)):
    conversation = _active_conversation(session, conversation_id)
    _ensure_no_active_run(session, conversation_id)
    conversation.archived_at = utcnow()
    conversation.updated_at = utcnow()
    session.commit()
    return conversation


@router.post("/conversations/{conversation_id}/restore", response_model=ConversationRead)
def restore_conversation(conversation_id: str, session: Session = Depends(get_session)):
    conversation = session.scalar(
        select(Conversation)
        .join(Project)
        .where(
            Conversation.id == conversation_id,
            Project.archived_at.is_(None),
            Conversation.archived_at.is_not(None),
        )
    )
    if not conversation:
        raise HTTPException(404, "归档对话不存在或项目已归档")
    conversation.archived_at = None
    conversation.updated_at = utcnow()
    session.commit()
    return conversation


@router.delete("/conversations/{conversation_id}", status_code=204)
def permanently_delete_conversation(
    conversation_id: str,
    session: Session = Depends(get_session),
):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    if conversation.archived_at is None:
        raise HTTPException(409, "只能永久删除已归档会话")
    project = session.get(Project, conversation.project_id)
    if not project or project.archived_at is not None:
        raise HTTPException(409, "请从归档项目中管理该会话")
    _ensure_no_active_run(session, conversation_id)
    storage_keys = conversation_storage_keys(session, [conversation_id])
    delete_conversation_runs(session, [conversation_id])
    session.execute(
        delete(ConversationPermissionGrant).where(
            ConversationPermissionGrant.conversation_id == conversation_id
        )
    )
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    delete_conversation_context(session, conversation_id)
    session.delete(conversation)
    session.commit()
    cleanup_unreferenced_blobs(session, storage_keys)


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageRead])
def list_messages(conversation_id: str, session: Session = Depends(get_session)):
    conversation = _active_conversation(session, conversation_id)
    messages = list(
        session.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.branch_id == conversation.current_branch_id,
                Message.is_context_only.is_(False),
            )
            .order_by(Message.seq)
        )
    )
    message_ids = [item.id for item in messages]
    runs_by_message = {}
    runs = list(session.scalars(
        select(ConversationRun).where(
            (ConversationRun.assistant_message_id.in_(message_ids))
            | (ConversationRun.user_message_id.in_(message_ids))
        )
    ))
    runs_by_id = {run.id: run for run in runs}
    for run in runs:
        runs_by_message[run.user_message_id] = run
        runs_by_message[run.assistant_message_id] = run
    guidance_by_run: dict[str, list[AppliedGuidanceRead]] = {}
    if runs_by_id:
        for event in session.scalars(
            select(RunEvent)
            .where(
                RunEvent.run_id.in_(runs_by_id),
                RunEvent.event_type == "guidance_applied",
            )
            .order_by(RunEvent.id)
        ):
            guidance_by_run.setdefault(event.run_id, []).append(
                AppliedGuidanceRead(
                    id=event.id,
                    content=event.detail,
                    created_at=event.created_at,
                )
            )
    raw_references = {item.id: json.loads(item.references_json or "[]") for item in messages}
    marked_references = iter(
        mark_deleted_references(
            session,
            [reference for item in messages for reference in raw_references[item.id]],
        )
    )
    response = []
    for item in messages:
        run = runs_by_message.get(item.id)
        citations = mark_deleted_sources(session, json.loads(item.citations_json or "[]"))
        response.append(
            MessageRead(
                id=item.id,
                role=item.role,
                content=item.content,
                citations=citations,
                model_label=item.model_label,
                status=item.status,
                error=item.error,
                references=[next(marked_references) for _ in raw_references[item.id]],
                attachments=item.attachments,
                guidance=(
                    guidance_by_run.get(run.id, [])
                    if run and item.id == run.assistant_message_id
                    else []
                ),
                run_id=run.id if run else None,
                run_status=run.status if run else None,
                run_kind=run.run_kind if run else None,
                created_at=item.created_at,
            )
        )
    return response
