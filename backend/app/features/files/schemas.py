from datetime import datetime

from pydantic import BaseModel, Field

from ...core.schemas import ORMModel


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = ""
    embedding_profile_id: str | None = None
    evidence_threshold: float = Field(default=0.35, ge=0, le=1)


class KnowledgeBaseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    embedding_profile_id: str | None = None
    evidence_threshold: float | None = Field(default=None, ge=0, le=1)


class KnowledgeBaseRead(ORMModel):
    id: str
    name: str
    description: str
    embedding_profile_id: str | None
    evidence_threshold: float
    retrieval_available: bool
    retrieval_unavailable_reason: str | None
    rag_state: str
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
