from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ModelProfileCreate(BaseModel):
    name: str
    kind: Literal["chat", "embedding"]
    provider: Literal["openai_compatible"] = "openai_compatible"
    base_url: str
    model: str
    dimensions: int | None = None
    api_key: str | None = None
    is_default: bool = False


class ModelProfileRead(ORMModel):
    id: str
    name: str
    kind: str
    provider: str
    base_url: str
    model: str
    dimensions: int | None
    is_default: bool
    created_at: datetime


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = ""
    embedding_profile_id: str | None = None
    evidence_threshold: float = Field(default=0.35, ge=0, le=1)


class KnowledgeBaseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    evidence_threshold: float | None = Field(default=None, ge=0, le=1)


class KnowledgeBaseRead(ORMModel):
    id: str
    name: str
    description: str
    embedding_profile_id: str
    evidence_threshold: float
    created_at: datetime
    updated_at: datetime


class DocumentRead(ORMModel):
    id: str
    knowledge_base_id: str
    name: str
    source_type: str
    source_uri: str | None
    mime_type: str | None
    status: str
    error: str | None
    chunk_count: int
    created_at: datetime
    updated_at: datetime


class JobRead(ORMModel):
    id: str
    knowledge_base_id: str
    document_id: str | None
    job_type: str
    status: str
    progress: int
    error: str | None
    created_at: datetime
    updated_at: datetime


class WebSourceCreate(BaseModel):
    url: str


class ZoteroSyncRead(BaseModel):
    total: int
    imported: int
    updated: int
    unchanged: int
    skipped: int
    job_ids: list[str]


class ConversationCreate(BaseModel):
    knowledge_base_id: str
    title: str = "新对话"


class ConversationRead(ORMModel):
    id: str
    knowledge_base_id: str
    title: str
    created_at: datetime
    updated_at: datetime


class MessageRead(ORMModel):
    id: str
    role: str
    content: str
    citations: list[dict[str, Any]] = []
    created_at: datetime


class ChatRequest(BaseModel):
    content: str = Field(min_length=1)


class Citation(BaseModel):
    index: int
    chunk_id: str
    document_id: str
    document_name: str
    section: str | None = None
    page: int | None = None
    locator: str | None = None
    excerpt: str
    score: float


class RetrievalHit(BaseModel):
    chunk_id: str
    document_id: str
    document_name: str
    text: str
    section: str | None = None
    page: int | None = None
    locator: str | None = None
    vector_rank: int | None = None
    vector_score: float | None = None
    fts_rank: int | None = None
    fts_score: float | None = None
    rrf_score: float = 0
    rerank_score: float | None = None


class RetrievalTrace(BaseModel):
    original_query: str
    rewritten_query: str
    hits: list[RetrievalHit]
    elapsed_ms: int


class RetrievalDebugRequest(BaseModel):
    knowledge_base_id: str
    query: str = Field(min_length=1)


class EvaluationDatasetCreate(BaseModel):
    knowledge_base_id: str
    name: str


class EvaluationCaseCreate(BaseModel):
    question: str
    reference_answer: str = ""
    relevant_document_ids: list[str] = []
    relevant_chunk_ids: list[str] = []


class EvaluationDatasetRead(ORMModel):
    id: str
    knowledge_base_id: str
    name: str
    created_at: datetime


class EvaluationRunRead(ORMModel):
    id: str
    dataset_id: str
    status: str
    config_json: str
    metrics_json: str
    results_json: str
    error: str | None
    created_at: datetime


class HealthRead(BaseModel):
    status: str
    database: bool
    ollama: bool
    chat_model: str
    embedding_model: str
