from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

NetworkProvider = Literal["tavily", "brave"]
SearchMode = Literal["balanced", "deep"]
SafeSearch = Literal["strict", "moderate", "off"]


class NetworkProviderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    api_key: str | None = Field(default=None, max_length=4096)
    clear_api_key: bool = False

    @model_validator(mode="after")
    def validate_secret_change(self) -> "NetworkProviderUpdate":
        if self.clear_api_key and self.api_key:
            raise ValueError("api_key 与 clear_api_key 不能同时设置")
        if self.api_key is not None and not self.api_key.strip():
            raise ValueError("api_key 不能为空")
        return self


class NetworkProviderRead(BaseModel):
    provider: NetworkProvider
    display_name: str
    enabled: bool
    configured: bool
    api_key_length: int = Field(ge=0, le=4096)
    updated_at: datetime | None


class NetworkProviderSecretRead(BaseModel):
    api_key: str


class NetworkProviderTestRead(BaseModel):
    ok: bool
    provider: NetworkProvider
    latency_ms: int
    result_count: int


class ProjectNetworkUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    search_enabled: bool
    fetch_enabled: bool
    search_provider: NetworkProvider
    search_mode: SearchMode
    safe_search: SafeSearch
    blocked_domains: list[str] = Field(default_factory=list, max_length=64)
    expected_sha256: str = Field(max_length=64)

    @model_validator(mode="after")
    def validate_expected_sha256(self) -> "ProjectNetworkUpdate":
        if self.expected_sha256 and (
            len(self.expected_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.expected_sha256)
        ):
            raise ValueError("expected_sha256 必须为空或 64 位小写十六进制")
        return self


class ProjectNetworkRead(BaseModel):
    enabled: bool
    search_enabled: bool
    fetch_enabled: bool
    search_provider: NetworkProvider
    search_mode: SearchMode
    safe_search: SafeSearch
    blocked_domains: list[str]
    sha256: str
    provider_configured: bool
    provider_enabled: bool
    search_available: bool
    fetch_available: bool
    updated_at: datetime | None
