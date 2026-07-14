from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from ...core.schemas import ORMModel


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
    max_output_tokens: int | None = Field(default=None, ge=512, le=200_000)
    api_key: str | None = None
    is_enabled: bool = True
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
    max_output_tokens: int | None = Field(default=None, ge=512, le=200_000)
    api_key: str | None = None
    is_enabled: bool | None = None


class ModelProfileRead(ORMModel):
    id: str
    name: str
    kind: str
    provider: str
    base_url: str
    model: str
    dimensions: int | None
    context_window: int | None
    max_output_tokens: int | None
    is_enabled: bool
    is_default: bool
    has_api_key: bool
    is_local: bool
    created_at: datetime
