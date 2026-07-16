from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


def _normalize_project_name(value: str) -> str:
    name = value.strip()
    if not name:
        raise ValueError("项目名称不能为空")
    return name


ProjectName = Annotated[str, AfterValidator(_normalize_project_name)]


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_path: str = Field(min_length=1, max_length=1000)
    name: ProjectName | None = Field(default=None, max_length=160)


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: ProjectName = Field(min_length=1, max_length=160)


class MountedKnowledgeBaseRead(BaseModel):
    id: str
    name: str


class ProjectRead(BaseModel):
    id: str
    name: str
    root_path: str
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    knowledge_bases: list[MountedKnowledgeBaseRead] = Field(default_factory=list)


class ProjectKnowledgeBasesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    knowledge_base_ids: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_unique_ids(self) -> "ProjectKnowledgeBasesUpdate":
        if len(self.knowledge_base_ids) != len(set(self.knowledge_base_ids)):
            raise ValueError("knowledge_base_ids 不能重复")
        return self


class ProjectDirectoryRead(BaseModel):
    name: str
    path: str


class ProjectDirectoryListing(BaseModel):
    path: str
    parent: str | None
    directories: list[ProjectDirectoryRead]
