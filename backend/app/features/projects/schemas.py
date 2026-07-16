from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from .shell_policy import ShellPolicyDocument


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


class ProjectShellPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy: ShellPolicyDocument
    expected_sha256: str = Field(max_length=64)

    @model_validator(mode="after")
    def validate_expected_sha256(self) -> "ProjectShellPolicyUpdate":
        if self.expected_sha256 and (
            len(self.expected_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.expected_sha256)
        ):
            raise ValueError("expected_sha256 必须为空或 64 位小写十六进制")
        return self


class ProjectShellPolicyRead(BaseModel):
    path: str
    source: Literal["default", "file"]
    status: Literal["valid", "invalid"]
    raw: str
    file_sha256: str
    policy_hash: str
    policy: ShellPolicyDocument | None
    errors: list[str] = Field(default_factory=list)
