from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...persistence.database import get_session
from ...persistence.models import (
    Conversation,
    Document,
    DocumentFolder,
    DocumentImportEntry,
    DocumentImportSession,
    DocumentImportSource,
    DocumentTag,
    DocumentTagAssignment,
    DocumentVersion,
    EvaluationCase,
    EvaluationDataset,
    EvaluationResult,
    EvaluationRun,
    IngestionJob,
    KnowledgeBase,
    KnowledgeBaseCleanup,
    ModelProfile,
    StorageOperation,
)
from ..chat.runs.models import ACTIVE_RUN_STATUSES, ConversationRun
from ..files.active_operations import active_knowledge_base_operation
from ..projects.models import ProjectKnowledgeBase
from ..files.schemas import KnowledgeBaseCreate, KnowledgeBaseRead, KnowledgeBaseUpdate
from .capabilities import default_embedding_profile, knowledge_base_read
from .folders import system_folders
from .knowledge_cleanup import (
    new_knowledge_base_cleanup,
    process_knowledge_base_cleanup,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["knowledge-bases"])


def _finish_knowledge_base_cleanup(
    session: Session, cleanup: KnowledgeBaseCleanup
) -> None:
    if cleanup.status == "failed":
        cleanup.status = "queued"
        session.commit()
    try:
        process_knowledge_base_cleanup(session, cleanup)
    except Exception:
        logger.exception(
            "Knowledge base cleanup deferred after committed deletion",
            extra={
                "kb_id": cleanup.knowledge_base_id,
                "cleanup_id": cleanup.id,
            },
        )


@router.get("/knowledge-bases", response_model=list[KnowledgeBaseRead])
def list_knowledge_bases(session: Session = Depends(get_session)):
    items = session.scalars(select(KnowledgeBase).order_by(KnowledgeBase.created_at.desc()))
    return [knowledge_base_read(session, item) for item in items]


@router.post("/knowledge-bases", response_model=KnowledgeBaseRead, status_code=201)
def create_knowledge_base(body: KnowledgeBaseCreate, session: Session = Depends(get_session)):
    profile = (
        session.get(ModelProfile, body.embedding_profile_id)
        if body.embedding_profile_id
        else default_embedding_profile(session)
    )
    if profile and (
        profile.kind != "embedding" or not profile.is_enabled or not profile.dimensions
    ):
        raise HTTPException(422, "Embedding 配置无效")
    kb = KnowledgeBase(
        name=body.name,
        description=body.description,
        embedding_profile_id=profile.id if profile else None,
        evidence_threshold=body.evidence_threshold,
    )
    session.add(kb)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "知识库名称已存在") from exc
    system_folders(session, kb.id)
    session.commit()
    return knowledge_base_read(session, kb)


@router.patch("/knowledge-bases/{kb_id}", response_model=KnowledgeBaseRead)
def update_knowledge_base(
    kb_id: str, body: KnowledgeBaseUpdate, session: Session = Depends(get_session)
):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        raise HTTPException(404, "知识库不存在")
    changes = body.model_dump(exclude_unset=True)
    if "embedding_profile_id" in changes and changes["embedding_profile_id"] != kb.embedding_profile_id:
        has_documents = session.scalar(
            select(Document.id).where(Document.knowledge_base_id == kb.id).limit(1)
        )
        if has_documents:
            raise HTTPException(409, "知识库已有资料，不能切换或解绑 Embedding")
        profile_id = changes["embedding_profile_id"]
        profile = session.get(ModelProfile, profile_id) if profile_id else None
        if profile_id and (
            not profile
            or profile.kind != "embedding"
            or not profile.is_enabled
            or not profile.dimensions
        ):
            raise HTTPException(422, "Embedding 配置无效")
    for key, value in changes.items():
        setattr(kb, key, value)
    session.commit()
    return knowledge_base_read(session, kb)


@router.delete("/knowledge-bases/{kb_id}", status_code=204)
def delete_knowledge_base(kb_id: str, session: Session = Depends(get_session)):
    kb = session.get(KnowledgeBase, kb_id)
    if not kb:
        cleanup = session.scalar(
            select(KnowledgeBaseCleanup).where(
                KnowledgeBaseCleanup.knowledge_base_id == kb_id
            )
        )
        if cleanup:
            _finish_knowledge_base_cleanup(session, cleanup)
            return
        raise HTTPException(404, "知识库不存在")
    claimed = session.execute(
        update(KnowledgeBase)
        .where(KnowledgeBase.id == kb_id)
        .values(updated_at=KnowledgeBase.updated_at)
    )
    if claimed.rowcount != 1:
        raise HTTPException(404, "知识库不存在")
    active_operation = active_knowledge_base_operation(session, kb_id)
    if active_operation:
        raise HTTPException(409, active_operation)
    documents = list(session.scalars(select(Document).where(Document.knowledge_base_id == kb_id)))
    affected_project_ids = list(
        session.scalars(
            select(ProjectKnowledgeBase.project_id).where(
                ProjectKnowledgeBase.knowledge_base_id == kb_id
            )
        )
    )
    if affected_project_ids:
        active_run = session.scalar(
            select(ConversationRun.id)
            .join(Conversation, Conversation.id == ConversationRun.conversation_id)
            .where(
                Conversation.project_id.in_(affected_project_ids),
                ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
            )
            .limit(1)
        )
        if active_run:
            raise HTTPException(409, "知识库仍被活动运行使用，请先结束相关运行")
    import_sessions = list(
        session.scalars(
            select(DocumentImportSession).where(
                DocumentImportSession.knowledge_base_id == kb_id
            )
        )
    )
    document_ids = [item.id for item in documents]
    import_session_ids = [item.id for item in import_sessions]
    cleanup = new_knowledge_base_cleanup(
        kb_id,
        document_ids,
        import_session_ids,
    )
    session.add(cleanup)
    if affected_project_ids:
        session.execute(
            delete(ProjectKnowledgeBase).where(
                ProjectKnowledgeBase.knowledge_base_id == kb_id
            )
        )
    session.execute(delete(IngestionJob).where(IngestionJob.knowledge_base_id == kb_id))
    datasets = list(
        session.scalars(
            select(EvaluationDataset.id).where(EvaluationDataset.knowledge_base_id == kb_id)
        )
    )
    if datasets:
        case_ids = list(
            session.scalars(
                select(EvaluationCase.id).where(EvaluationCase.dataset_id.in_(datasets))
            )
        )
        run_ids = list(
            session.scalars(select(EvaluationRun.id).where(EvaluationRun.dataset_id.in_(datasets)))
        )
        if case_ids or run_ids:
            session.execute(
                delete(EvaluationResult).where(
                    (EvaluationResult.case_id.in_(case_ids))
                    | (EvaluationResult.run_id.in_(run_ids))
                )
            )
        session.execute(delete(EvaluationCase).where(EvaluationCase.dataset_id.in_(datasets)))
        session.execute(delete(EvaluationRun).where(EvaluationRun.dataset_id.in_(datasets)))
    session.execute(delete(EvaluationDataset).where(EvaluationDataset.knowledge_base_id == kb_id))
    if import_session_ids:
        session.execute(
            delete(DocumentImportEntry).where(
                DocumentImportEntry.session_id.in_(import_session_ids)
            )
        )
        session.execute(
            delete(DocumentImportSession).where(DocumentImportSession.id.in_(import_session_ids))
        )
    if document_ids:
        session.execute(
            delete(StorageOperation).where(StorageOperation.document_id.in_(document_ids))
        )
        session.execute(
            delete(DocumentVersion).where(DocumentVersion.document_id.in_(document_ids))
        )
        session.execute(
            delete(DocumentTagAssignment).where(
                DocumentTagAssignment.document_id.in_(document_ids)
            )
        )
    session.execute(delete(Document).where(Document.knowledge_base_id == kb_id))
    session.execute(
        delete(StorageOperation).where(StorageOperation.knowledge_base_id == kb_id)
    )
    session.execute(
        delete(DocumentImportSource).where(DocumentImportSource.knowledge_base_id == kb_id)
    )
    session.execute(delete(DocumentTag).where(DocumentTag.knowledge_base_id == kb_id))
    session.execute(delete(DocumentFolder).where(DocumentFolder.knowledge_base_id == kb_id))
    session.delete(kb)
    try:
        session.commit()
    except Exception:
        session.rollback()
        raise
    _finish_knowledge_base_cleanup(session, cleanup)
