from pydantic import BaseModel


class HealthRead(BaseModel):
    app_version: str
    api_protocol_version: int
    status: str
    database: bool
    ollama: bool
    ollama_enabled: bool
    chat_model: str
    embedding_model: str
    rag_state: str
    rag_error: str
    embedding_ready: bool
    reranker_ready: bool
    rag_enabled: bool
    rag_auto_start: bool
