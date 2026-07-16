import json

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ...ingestion.chunking import token_count
from ...persistence.database import get_session
from ...persistence.models import (
    EMPTY_CONVERSATION_MEMORY,
    Conversation,
    KnowledgeBase,
    Message,
    ModelProfile,
    utcnow,
)
from ...runtime.workspace.paths import Workspace
from ..chat.models import ConversationRun
from ..chat.context_budget import (
    preview_chat_context,
    preview_deep_research_context,
)
from ..research.tools import research_registry
from ..tools.code_read import code_read_tools
from ..tools.knowledge import KnowledgeScope, knowledge_tools
from ..tools.workspace_tools import chat_workspace_tools
from ..chat.memory import (
    MemoryConflictError,
    MemoryMaintenanceError,
    maintain_conversation_memory,
    memory_token_limit,
)
from ..chat.memory_schema import (
    MEMORY_CATEGORIES,
    ConversationMemoryV2,
    canonical_memory_json,
    validate_memory,
)
from ..chat.schemas import (
    ConversationCreate,
    ContextBudgetRead,
    ConversationMemoryRead,
    ConversationRead,
    ConversationUpdate,
    MemoryCompactRead,
    MemoryItemRead,
    MessageRead,
)
from ..chat.service import delete_conversation_runs
from .folders import descendant_folder_ids

router = APIRouter(tags=["conversations"])
ACTIVE_RUN_STATUSES = {"queued", "running", "canceling", "awaiting_approval"}


def _default_chat_profile(session: Session) -> ModelProfile:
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


@router.post("/conversations", response_model=ConversationRead, status_code=201)
def create_conversation(body: ConversationCreate, session: Session = Depends(get_session)):
    if not session.get(KnowledgeBase, body.knowledge_base_id):
        raise HTTPException(404, "知识库不存在")
    profile = (
        session.get(ModelProfile, body.chat_profile_id)
        if body.chat_profile_id
        else _default_chat_profile(session)
    )
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise HTTPException(422, "对话模型配置无效")
    conversation = Conversation(**body.model_dump(exclude={"chat_profile_id"}))
    conversation.chat_profile_id = profile.id
    session.add(conversation)
    session.commit()
    return conversation


@router.get("/conversations", response_model=list[ConversationRead])
def list_conversations(
    knowledge_base_id: str | None = None, session: Session = Depends(get_session)
):
    query = select(Conversation)
    if knowledge_base_id:
        query = query.where(Conversation.knowledge_base_id == knowledge_base_id)
    return list(session.scalars(query.order_by(Conversation.updated_at.desc())))


@router.get(
    "/knowledge-bases/{knowledge_base_id}/context-preview",
    response_model=ContextBudgetRead,
)
def get_context_preview(
    knowledge_base_id: str,
    profile_id: str,
    conversation_id: str | None = None,
    mode: str = Query(default="chat", pattern="^(chat|deep_research)$"),
    thinking_effort: str = Query(
        default="off",
        pattern="^(off|low|medium|high|xhigh)$",
    ),
    retrieval_folder_ids: list[str] = Query(default=[]),
    code_tools_enabled: bool = False,
    workspace_root: str | None = Query(default=None, max_length=1000),
    session: Session = Depends(get_session),
):
    knowledge_base = session.get(KnowledgeBase, knowledge_base_id)
    if not knowledge_base:
        raise HTTPException(404, "知识库不存在")
    profile = session.get(ModelProfile, profile_id)
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise HTTPException(422, "对话模型配置无效")
    conversation = session.get(Conversation, conversation_id) if conversation_id else None
    if conversation_id and (
        not conversation or conversation.knowledge_base_id != knowledge_base_id
    ):
        raise HTTPException(404, "对话不存在")
    try:
        folder_ids = list(dict.fromkeys(retrieval_folder_ids))
        descendant_folder_ids(session, knowledge_base_id, folder_ids)
        workspace = None
        if code_tools_enabled:
            if not workspace_root:
                raise ValueError("启用代码工具时必须选择工作区")
            workspace = Workspace.open(workspace_root)
        elif workspace_root:
            raise ValueError("未启用代码工具时不能设置工作区")
        knowledge_scope = KnowledgeScope(
            knowledge_base.id,
            tuple(folder_ids),
            profile.id,
        )
        research_tools = [*knowledge_tools(knowledge_scope)]
        if workspace is not None:
            research_tools.extend(code_read_tools(workspace))
        preview = (
            preview_deep_research_context(
                profile,
                thinking_effort,
                research_registry(tuple(research_tools)),
            )
            if mode == "deep_research"
            else preview_chat_context(
                session,
                knowledge_base=knowledge_base,
                conversation=conversation,
                profile=profile,
                thinking_effort=thinking_effort,
                folder_ids=folder_ids,
                extra_tools=(
                    tuple(chat_workspace_tools(workspace)) if workspace is not None else ()
                ),
            )
        )
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    limits = preview.limits
    return ContextBudgetRead(
        mode=mode,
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
    )


@router.get("/conversations/{conversation_id}/memory", response_model=ConversationMemoryRead)
def get_conversation_memory(
    conversation_id: str,
    session: Session = Depends(get_session),
):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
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
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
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
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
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
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    _ensure_no_active_run(session, conversation_id)
    delete_conversation_runs(session, [conversation_id])
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    conversation.memory_json = EMPTY_CONVERSATION_MEMORY
    conversation.memory_until_message_id = None
    conversation.updated_at = utcnow()
    session.commit()


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str, session: Session = Depends(get_session)):
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    _ensure_no_active_run(session, conversation_id)
    delete_conversation_runs(session, [conversation_id])
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    session.delete(conversation)
    session.commit()


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageRead])
def list_messages(conversation_id: str, session: Session = Depends(get_session)):
    if not session.get(Conversation, conversation_id):
        raise HTTPException(404, "对话不存在")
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
    response = []
    for item in messages:
        run = runs_by_message.get(item.id)
        response.append(
            MessageRead(
                id=item.id,
                role=item.role,
                content=item.content,
                citations=json.loads(item.citations_json),
                model_label=item.model_label,
                status=item.status,
                error=item.error,
                retrieval_folder_ids=json.loads(item.retrieval_folder_ids_json or "[]"),
                report_summary=item.report_summary,
                run_id=run.id if run else None,
                run_mode=run.mode if run else None,
                run_status=run.status if run else None,
                created_at=item.created_at,
            )
        )
    return response
