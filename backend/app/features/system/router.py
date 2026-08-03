from fastapi import APIRouter, Depends
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...persistence.database import get_session
from ...persistence.models import ModelProfile
from ...version import API_PROTOCOL_VERSION, APP_VERSION
from ..rag.runtime import rag_runtime
from .schemas import HealthRead

settings = get_settings()
router = APIRouter(tags=["system"])


@router.get("/health", response_model=HealthRead)
async def health(session: Session = Depends(get_session)) -> HealthRead:
    database_ok = bool(session.scalar(text("SELECT 1")))
    chat = session.scalar(
        select(ModelProfile).where(
            ModelProfile.kind == "chat",
            ModelProfile.is_enabled.is_(True),
            ModelProfile.is_default.is_(True),
        )
    )
    embedding = session.scalar(
        select(ModelProfile).where(
            ModelProfile.kind == "embedding",
            ModelProfile.is_enabled.is_(True),
            ModelProfile.is_default.is_(True),
        )
    )
    local_enabled = session.scalar(
        select(ModelProfile.id).where(
            ModelProfile.is_enabled.is_(True),
            ModelProfile.provider == "ollama",
        )
    )
    rag_status = rag_runtime.status
    return HealthRead(
        app_version=APP_VERSION,
        api_protocol_version=API_PROTOCOL_VERSION,
        status="ok" if database_ok else "error",
        database=database_ok,
        ollama=rag_status.embedding_ready,
        ollama_enabled=bool(local_enabled),
        chat_model=chat.model if chat else "",
        embedding_model=embedding.model if embedding else "",
        rag_state=rag_status.state,
        rag_error=rag_status.error,
        embedding_ready=rag_status.embedding_ready,
        reranker_ready=rag_status.reranker_ready,
        rag_enabled=rag_status.enabled,
        rag_auto_start=settings.rag_auto_start,
    )
