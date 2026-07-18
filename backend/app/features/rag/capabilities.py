from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...persistence.models import KnowledgeBase, ModelProfile
from ...runtime.rag_runtime import RagUnavailable, rag_runtime
from ..files.schemas import KnowledgeBaseRead


@dataclass(frozen=True)
class RetrievalCapability:
    embedding_configured: bool
    available: bool
    reason: str | None
    profile: ModelProfile | None


def default_embedding_profile(session: Session) -> ModelProfile | None:
    return session.scalar(
        select(ModelProfile).where(
            ModelProfile.kind == "embedding",
            ModelProfile.is_enabled.is_(True),
            ModelProfile.is_default.is_(True),
        )
    )


def retrieval_capability(session: Session, kb: KnowledgeBase) -> RetrievalCapability:
    profile = (
        session.get(ModelProfile, kb.embedding_profile_id)
        if kb.embedding_profile_id
        else None
    )
    if rag_runtime.status.state == "disabled":
        configured = bool(
            profile
            and profile.kind == "embedding"
            and profile.dimensions
            and profile.is_enabled
        )
        return RetrievalCapability(configured, False, "rag_disabled", profile)
    if not kb.embedding_profile_id:
        return RetrievalCapability(False, False, "embedding_not_configured", None)
    if not profile or profile.kind != "embedding" or not profile.dimensions:
        return RetrievalCapability(False, False, "embedding_invalid", profile)
    if not profile.is_enabled:
        return RetrievalCapability(False, False, "embedding_disabled", profile)

    state = rag_runtime.status.state
    if state == "ready":
        return RetrievalCapability(True, True, None, profile)
    if state in {"starting", "warming_embedding", "warming_reranker"}:
        return RetrievalCapability(True, False, "rag_starting", profile)
    return RetrievalCapability(True, False, "rag_failed", profile)


def knowledge_base_read(session: Session, kb: KnowledgeBase) -> KnowledgeBaseRead:
    capability = retrieval_capability(session, kb)
    return KnowledgeBaseRead(
        id=kb.id,
        name=kb.name,
        description=kb.description,
        embedding_profile_id=kb.embedding_profile_id,
        evidence_threshold=kb.evidence_threshold,
        retrieval_available=capability.available,
        retrieval_unavailable_reason=capability.reason,
        rag_state=rag_runtime.status.state,
        created_at=kb.created_at,
        updated_at=kb.updated_at,
    )


async def require_rag(session: Session, kb: KnowledgeBase) -> ModelProfile:
    capability = retrieval_capability(session, kb)
    if not capability.embedding_configured or not capability.profile:
        raise HTTPException(409, "知识库尚未配置可用的 Embedding")
    try:
        await rag_runtime.wait_ready()
    except RagUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    return capability.profile
