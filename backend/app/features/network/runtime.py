from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from .service import load_project_network, provider_config


class RunNetworkSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = 1
    enabled: bool = False
    search_enabled: bool = False
    fetch_enabled: bool = False
    search_provider: str = "tavily"
    search_mode: str = "balanced"
    safe_search: str = "moderate"
    blocked_domains: tuple[str, ...] = ()
    credential_ref: str = ""
    provider_enabled: bool = False
    provider_configured: bool = False
    policy_hash: str = Field(default="", max_length=64)

    def search_unavailable_reason(self) -> str:
        if not self.enabled:
            return "项目联网功能未启用"
        if not self.search_enabled:
            return "项目网页搜索未启用"
        if not self.provider_enabled:
            return "搜索供应商未启用"
        if not self.provider_configured or not self.credential_ref:
            return "搜索供应商未配置 API Key"
        return ""

    def fetch_unavailable_reason(self) -> str:
        if not self.enabled:
            return "项目联网功能未启用"
        if not self.fetch_enabled:
            return "项目网页读取未启用"
        return ""

    @property
    def search_available(self) -> bool:
        return not self.search_unavailable_reason()

    @property
    def fetch_available(self) -> bool:
        return not self.fetch_unavailable_reason()


def create_run_network_snapshot(session: Session, project_id: str) -> RunNetworkSnapshot:
    settings = load_project_network(session, project_id)
    provider = provider_config(session, settings.search_provider)
    payload = {
        "version": 1,
        "enabled": settings.enabled,
        "search_enabled": settings.search_enabled,
        "fetch_enabled": settings.fetch_enabled,
        "search_provider": settings.search_provider,
        "search_mode": settings.search_mode,
        "safe_search": settings.safe_search,
        "blocked_domains": settings.blocked_domains,
        "credential_ref": provider.credential_ref if provider and provider.credential_ref else "",
        "provider_enabled": settings.provider_enabled,
        "provider_configured": settings.provider_configured,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return RunNetworkSnapshot(
        **payload,
        policy_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
    )


def parse_run_network_snapshot(raw: str) -> RunNetworkSnapshot:
    return RunNetworkSnapshot.model_validate_json(raw or "{}")
