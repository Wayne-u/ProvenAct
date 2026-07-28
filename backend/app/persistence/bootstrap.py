from sqlalchemy import select

from ..core.config import AGENT_MAX_OUTPUT_TOKENS, get_settings
from .database import SessionLocal
from .models import ModelProfile


def _seed_model_profiles() -> None:
    settings = get_settings()
    with SessionLocal() as session:
        if session.scalar(select(ModelProfile.id).limit(1)):
            return
        session.add_all(
            [
                ModelProfile(
                    name="Ollama Chat",
                    kind="chat",
                    provider="ollama",
                    base_url=settings.ollama_base_url,
                    model=settings.local_chat_model,
                    context_window=200000,
                    max_output_tokens=AGENT_MAX_OUTPUT_TOKENS,
                    is_enabled=settings.local_chat_enabled,
                    is_default=settings.local_chat_enabled,
                ),
                ModelProfile(
                    name="Ollama Embedding",
                    kind="embedding",
                    provider="ollama",
                    base_url=settings.ollama_base_url,
                    model=settings.rag_embedding_model,
                    dimensions=settings.rag_embedding_dimensions,
                    is_enabled=settings.rag_local_embedding_enabled,
                    is_default=settings.rag_local_embedding_enabled,
                ),
            ]
        )
        session.commit()


def initialize_application_data() -> None:
    from ..features.auth.service import bootstrap_admin
    from ..features.rag.folders import initialize_folder_structure

    _seed_model_profiles()
    initialize_folder_structure()
    bootstrap_admin()
