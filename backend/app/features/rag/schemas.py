from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from ...core.schemas import ORMModel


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
    context_budget_policy: Literal["adaptive", "economy"] = "adaptive"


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


class RagRuntimeUpdate(BaseModel):
    enabled: bool


class RagRuntimeRead(BaseModel):
    enabled: bool
    auto_start: bool
    state: str
    error: str
    embedding_ready: bool
    reranker_ready: bool
