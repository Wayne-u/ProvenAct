from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


class AuthUserRead(BaseModel):
    username: str
    is_admin: bool
    must_change_password: bool


class ModelProfileCreate(BaseModel):
    name: str
    kind: Literal["chat", "embedding"]
    provider: Literal[
        "ollama", "openai", "deepseek", "siliconflow", "opencode_go", "openai_compatible"
    ] = "openai_compatible"
    base_url: str
    model: str
    dimensions: int | None = None
    api_key: str | None = None
    is_default: bool = False


class ModelProfileUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    provider: (
        Literal["ollama", "openai", "deepseek", "siliconflow", "opencode_go", "openai_compatible"]
        | None
    ) = None
    base_url: str | None = Field(default=None, min_length=1, max_length=500)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    dimensions: int | None = Field(default=None, ge=1)
    api_key: str | None = None


class ModelProfileRead(ORMModel):
    id: str
    name: str
    kind: str
    provider: str
    base_url: str
    model: str
    dimensions: int | None
    is_default: bool
    has_api_key: bool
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
    chat_profile_id: str | None = None
    thinking_enabled: bool = False
    thinking_effort: Literal["low", "medium", "high", "xhigh"] = "medium"


class ConversationUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    chat_profile_id: str | None = None
    thinking_enabled: bool | None = None
    thinking_effort: Literal["low", "medium", "high", "xhigh"] | None = None


class ConversationRead(ORMModel):
    id: str
    knowledge_base_id: str
    title: str
    chat_profile_id: str | None
    thinking_enabled: bool
    thinking_effort: str
    created_at: datetime
    updated_at: datetime


class MessageRead(ORMModel):
    id: str
    role: str
    content: str
    citations: list[dict[str, Any]] = []
    model_label: str = ""
    status: str = "succeeded"
    error: str | None = None
    created_at: datetime


class ChatRequest(BaseModel):
    content: str = Field(min_length=1)
    chat_profile_id: str | None = None
    thinking_enabled: bool | None = None
    thinking_effort: Literal["low", "medium", "high", "xhigh"] | None = None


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
