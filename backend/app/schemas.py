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
    context_window: int | None = Field(default=None, ge=4096, le=2_000_000)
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
    context_window: int | None = Field(default=None, ge=4096, le=2_000_000)
    api_key: str | None = None


class ModelProfileRead(ORMModel):
    id: str
    name: str
    kind: str
    provider: str
    base_url: str
    model: str
    dimensions: int | None
    context_window: int | None
    is_default: bool
    has_api_key: bool
    created_at: datetime


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = ""
    embedding_profile_id: str | None = None
    planner_profile_id: str | None = None
    local_fallback_profile_id: str | None = None
    evidence_threshold: float = Field(default=0.35, ge=0, le=1)


class KnowledgeBaseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    evidence_threshold: float | None = Field(default=None, ge=0, le=1)
    planner_profile_id: str | None = None
    local_fallback_profile_id: str | None = None


class KnowledgeBaseRead(ORMModel):
    id: str
    name: str
    description: str
    embedding_profile_id: str
    planner_profile_id: str | None
    local_fallback_profile_id: str | None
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
    folder_ids: list[str] = Field(default_factory=list)
    primary_folder_id: str | None = None
    tag_ids: list[str] = Field(default_factory=list)
    source_relative_path: str | None = None
    version_count: int = 1
    deleted_at: datetime | None = None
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


class DocumentListRead(BaseModel):
    items: list[DocumentRead]
    total: int
    offset: int = 0
    limit: int = 50


class FolderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    parent_id: str | None = None


class FolderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    parent_id: str | None = None


class FolderRead(ORMModel):
    id: str
    knowledge_base_id: str
    parent_id: str | None
    name: str
    source_kind: str
    external_key: str | None
    is_system: bool
    direct_document_count: int = 0
    total_document_count: int = 0


class FolderMembershipBulk(BaseModel):
    document_ids: list[str] = Field(min_length=1)
    add_folder_ids: list[str] = Field(default_factory=list)
    remove_folder_ids: list[str] = Field(default_factory=list)


class DocumentMoveBulk(BaseModel):
    document_ids: list[str] = Field(min_length=1)
    folder_id: str


class TagCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    color: str = Field(default="#2c7569", pattern=r"^#[0-9A-Fa-f]{6}$")


class TagRead(ORMModel):
    id: str
    knowledge_base_id: str
    name: str
    color: str
    document_count: int = 0


class TagBulk(BaseModel):
    document_ids: list[str] = Field(min_length=1)
    add_tag_ids: list[str] = Field(default_factory=list)
    remove_tag_ids: list[str] = Field(default_factory=list)


class DocumentVersionRead(ORMModel):
    id: str
    document_id: str
    version_number: int
    is_active: bool
    sha256: str
    size_bytes: int
    mime_type: str | None
    status: str
    error_message: str | None
    chunk_count: int
    created_at: datetime


class TrashBulk(BaseModel):
    document_ids: list[str] = Field(default_factory=list)
    folder_ids: list[str] = Field(default_factory=list)


class DocumentBulk(BaseModel):
    document_ids: list[str] = Field(min_length=1)


class WebSourceCreate(BaseModel):
    url: str
    folder_id: str | None = None


class ZoteroCollectionRead(BaseModel):
    key: str
    name: str
    parent_key: str | None = None
    item_count: int = 0


class ZoteroSyncRequest(BaseModel):
    collection_keys: list[str] = Field(default_factory=list)
    include_unfiled: bool = False


class ZoteroSyncRead(BaseModel):
    total: int
    imported: int
    updated: int
    unchanged: int
    reclassified: int = 0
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
    active_retrieval_folder_ids: list[str] = Field(default_factory=list)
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
    retrieval_folder_ids: list[str] = Field(default_factory=list)
    scope_source: str = "default"
    failure_stage: str | None = None
    locally_retryable: bool = False
    created_at: datetime


class ChatRequest(BaseModel):
    content: str = Field(min_length=1)
    chat_profile_id: str | None = None
    thinking_enabled: bool | None = None
    thinking_effort: Literal["low", "medium", "high", "xhigh"] | None = None
    retrieval_folder_ids: list[str] = Field(default_factory=list)
    scope_action: Literal["set", "inherit", "reset"] = "inherit"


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
    parent_id: str | None = None
    support_text: str = ""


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
    parent_id: str
    heading_path: str = ""
    content_kind: str = "text"
    page_start: int | None = None
    page_end: int | None = None
    line_start: int | None = None
    line_end: int | None = None


class SelectedEvidence(RetrievalHit):
    support_text: str
    token_count: int


class RetrievalTrace(BaseModel):
    original_query: str
    standalone_question: str
    route: str
    intent: str
    subqueries: list[str]
    candidates: list[RetrievalHit]
    selected_evidence: list[SelectedEvidence]
    model_calls: list[dict[str, Any]] = Field(default_factory=list)
    timings: dict[str, int] = Field(default_factory=dict)
    elapsed_ms: int


class RetrievalDebugRequest(BaseModel):
    knowledge_base_id: str
    query: str = Field(min_length=1)
    retrieval_folder_ids: list[str] = Field(default_factory=list)
    retrieval_tag_ids: list[str] = Field(default_factory=list)
    chat_profile_id: str | None = None


class EvaluationDatasetCreate(BaseModel):
    knowledge_base_id: str
    name: str


class EvaluationCaseCreate(BaseModel):
    question: str
    reference_answer: str = ""
    answerable: bool = True
    expected_document_ids: list[str] = Field(default_factory=list)
    expected_evidence_texts: list[str] = Field(default_factory=list)
    retrieval_folder_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    notes: str = ""
    status: Literal["draft", "approved"] = "draft"


class EvaluationCaseUpdate(BaseModel):
    question: str | None = None
    reference_answer: str | None = None
    answerable: bool | None = None
    expected_document_ids: list[str] | None = None
    expected_evidence_texts: list[str] | None = None
    retrieval_folder_ids: list[str] | None = None
    tags: list[str] | None = None
    notes: str | None = None
    status: Literal["draft", "approved"] | None = None


class EvaluationResultReview(BaseModel):
    human_score: int = Field(ge=0, le=5)
    human_notes: str = ""


class EvaluationRunCreate(BaseModel):
    answer_profile_id: str
    judge_profile_id: str
    planner_profile_id: str | None = None
    context_budget_policy: Literal["adaptive", "economy", "local_12k"] = "adaptive"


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
    error: str | None
    created_at: datetime


class HealthRead(BaseModel):
    status: str
    database: bool
    ollama: bool
    chat_model: str
    embedding_model: str
