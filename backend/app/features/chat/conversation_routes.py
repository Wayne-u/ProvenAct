import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ...ingestion.chunking import token_count
from ...persistence.database import get_session
from ...persistence.models import (
    EMPTY_CONVERSATION_MEMORY,
    Conversation,
    Message,
    ModelProfile,
    utcnow,
)
from ..projects.models import Project
from ..projects.shell_policy import ShellPolicyFileError, load_shell_policy
from ..projects.locking import claim_project_write
from ..research.scope_context import scope_instruction
from .models import ACTIVE_RUN_STATUSES, ConversationPermissionGrant, ConversationRun
from .context_budget import (
    preview_chat_context,
    preview_deep_research_context,
)
from .citations import mark_deleted_references, mark_deleted_sources
from ..research.tools import research_registry
from ..tools.code_read import code_read_tools
from ..tools.knowledge import knowledge_tools
from ..tools.workspace_tools import chat_workspace_tools
from .memory import (
    MemoryConflictError,
    MemoryMaintenanceError,
    maintain_conversation_memory,
    memory_token_limit,
)
from .memory_schema import (
    MEMORY_CATEGORIES,
    ConversationMemoryV2,
    canonical_memory_json,
    validate_memory,
)
from .schemas import (
    ConversationCreate,
    ContextBudgetRead,
    ContextPreviewCreate,
    ConversationMemoryRead,
    ConversationRead,
    ConversationUpdate,
    MemoryCompactRead,
    MemoryItemRead,
    MessageRead,
)
from .scope import ScopeError, knowledge_tool_scopes, resolve_run_scope
from .run_cleanup import delete_conversation_runs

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
    session.commit()
    return conversation


@router.get("/conversations", response_model=list[ConversationRead])
def list_conversations(
    project_id: str | None = None, session: Session = Depends(get_session)
):
    query = select(Conversation).join(Project).where(Project.archived_at.is_(None))
    if project_id:
        query = query.where(Conversation.project_id == project_id)
    return list(session.scalars(query.order_by(Conversation.updated_at.desc())))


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
    conversation = (
        session.get(Conversation, body.conversation_id) if body.conversation_id else None
    )
    if body.conversation_id and (
        not conversation or conversation.project_id != project_id
    ):
        raise HTTPException(404, "对话不存在")
    try:
        resolved = resolve_run_scope(session, project_id, body.references)
        knowledge_scopes = knowledge_tool_scopes(resolved.snapshot, profile.id)
        folder_ids = [
            folder_id for scope in knowledge_scopes for folder_id in scope.retrieval_folder_ids
        ]
        research_tools = [
            *knowledge_tools(knowledge_scopes),
            *code_read_tools(resolved.workspace),
        ]
        if body.mode == "deep_research":
            preview = preview_deep_research_context(
                profile,
                body.thinking_effort,
                research_registry(tuple(research_tools)),
                scope_instruction(resolved.snapshot),
            )
        else:
            project = session.get(Project, project_id)
            if not project:
                raise ScopeError(404, "project_not_found", "项目不存在")
            try:
                shell_enabled = load_shell_policy(project).status == "valid"
            except ShellPolicyFileError:
                shell_enabled = False
            preview = preview_chat_context(
                session,
                knowledge_scopes=knowledge_scopes,
                conversation=conversation,
                profile=profile,
                thinking_effort=body.thinking_effort,
                folder_ids=folder_ids,
                knowledge_required=resolved.snapshot.knowledge_explicit,
                workspace_paths=tuple(resolved.snapshot.workspace_paths),
                extra_tools=tuple(
                    chat_workspace_tools(
                        resolved.workspace,
                        shell_enabled=shell_enabled,
                    )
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
    return ContextBudgetRead(
        mode=body.mode,
        context_window=limits.context_window,
        input_limit=limits.input_tokens,
        available_tokens=preview.available_tokens,
        system_tokens=preview.system_tokens,
        memory_tokens=preview.memory_tokens,
        history_tokens=preview.history_tokens,
        tool_schema_tokens=preview.tool_schema_tokens,
        tool_current_tokens=preview.tool_current_tokens,
        tool_min_tokens=limits.tool_min_tokens,
        tool_soft_tokens=limits.tool_tokens,
        tool_hard_tokens=preview.tool_hard_tokens,
        output_tokens=limits.output_tokens,
        safety_tokens=limits.safety_tokens,
        scope=resolved.snapshot.model_dump(mode="json"),
    )


@router.get("/conversations/{conversation_id}/memory", response_model=ConversationMemoryRead)
def get_conversation_memory(
    conversation_id: str,
    session: Session = Depends(get_session),
):
    conversation = _active_conversation(session, conversation_id)
    profile = session.get(ModelProfile, conversation.chat_profile_id)
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise HTTPException(422, "对话模型配置无效")
    token_limit = memory_token_limit(profile)
    memory = ConversationMemoryV2.model_validate_json(conversation.memory_json)
    source_ids = {
        item.source_message_id
        for category in MEMORY_CATEGORIES
        for item in getattr(memory, category)
    }
    sources = {
        message.id: message
        for message in session.scalars(
            select(Message).where(
                Message.conversation_id == conversation_id,
                Message.id.in_(source_ids),
                Message.status == "succeeded",
                Message.role.in_(("user", "assistant")),
            )
        )
    } if source_ids else {}
    memory = validate_memory(
        memory,
        source_roles={source_id: source.role for source_id, source in sources.items()},
        token_limit=token_limit,
    )

    def item_read(item) -> MemoryItemRead:
        source = sources[item.source_message_id]
        return MemoryItemRead(
            text=item.text,
            source_message_id=item.source_message_id,
            source_role=source.role,
            source_created_at=source.created_at,
        )

    values = {
        category: [item_read(item) for item in getattr(memory, category)]
        for category in MEMORY_CATEGORIES
    }
    content = canonical_memory_json(memory)
    return ConversationMemoryRead(
        version=2,
        token_count=token_count(content),
        token_limit=token_limit,
        boundary_message_id=conversation.memory_until_message_id,
        **values,
    )


@router.post(
    "/conversations/{conversation_id}/compact",
    response_model=MemoryCompactRead,
)
async def compact_conversation(
    conversation_id: str,
    session: Session = Depends(get_session),
):
    conversation = _active_conversation(session, conversation_id)
    _ensure_no_active_run(session, conversation_id)
    profile = session.get(ModelProfile, conversation.chat_profile_id)
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise HTTPException(422, "对话模型配置无效")
    try:
        result = await maintain_conversation_memory(
            conversation_id,
            profile,
            force=True,
        )
    except MemoryConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except MemoryMaintenanceError as exc:
        raise HTTPException(502, str(exc)) from exc
    return MemoryCompactRead(
        status=result.status,
        boundary_message_id=result.boundary_message_id,
    )


@router.patch("/conversations/{conversation_id}", response_model=ConversationRead)
def update_conversation(
    conversation_id: str,
    body: ConversationUpdate,
    session: Session = Depends(get_session),
):
    conversation = _active_conversation(session, conversation_id)
    changes = body.model_dump(exclude_unset=True)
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
    conversation = _active_conversation(session, conversation_id)
    _ensure_no_active_run(session, conversation_id)
    delete_conversation_runs(session, [conversation_id])
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    session.execute(
        update(Conversation)
        .where(Conversation.id == conversation.id)
        .values(
            memory_json=EMPTY_CONVERSATION_MEMORY,
            memory_until_message_id=None,
            memory_revision=Conversation.memory_revision + 1,
            updated_at=utcnow(),
        )
    )
    session.commit()


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str, session: Session = Depends(get_session)):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    _ensure_no_active_run(session, conversation_id)
    delete_conversation_runs(session, [conversation_id])
    session.execute(
        delete(ConversationPermissionGrant).where(
            ConversationPermissionGrant.conversation_id == conversation_id
        )
    )
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    session.delete(conversation)
    session.commit()


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageRead])
def list_messages(conversation_id: str, session: Session = Depends(get_session)):
    _active_conversation(session, conversation_id)
    messages = list(
        session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at)
        )
    )
    assistant_ids = [item.id for item in messages if item.role == "assistant"]
    runs_by_message = {
        run.assistant_message_id: run
        for run in session.scalars(
            select(ConversationRun).where(
                ConversationRun.assistant_message_id.in_(assistant_ids)
            )
        )
    } if assistant_ids else {}
    raw_references = {
        item.id: json.loads(item.references_json or "[]") for item in messages
    }
    marked_references = iter(
        mark_deleted_references(
            session,
            [
                reference
                for item in messages
                for reference in raw_references[item.id]
            ],
        )
    )
    response = []
    for item in messages:
        run = runs_by_message.get(item.id)
        citations = mark_deleted_sources(
            session, json.loads(item.citations_json or "[]")
        )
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
                report_summary=item.report_summary,
                run_id=run.id if run else None,
                run_mode=run.mode if run else None,
                run_status=run.status if run else None,
                created_at=item.created_at,
            )
        )
    return response
