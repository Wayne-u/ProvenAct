from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from ...core.credentials import delete_secret, read_secret, save_secret
from ...persistence.models import utcnow
from ..projects.models import Project
from .domains import DomainPolicyError, normalize_domains
from .models import NetworkProviderConfig, ProjectNetworkSettings
from .schemas import NetworkProviderUpdate, ProjectNetworkUpdate

PROVIDERS = {"tavily": "Tavily", "brave": "Brave"}


class NetworkSettingsError(ValueError):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


@dataclass(frozen=True)
class ProjectNetworkSnapshot:
    enabled: bool
    search_enabled: bool
    fetch_enabled: bool
    search_provider: str
    search_mode: str
    safe_search: str
    blocked_domains: tuple[str, ...]
    sha256: str
    provider_configured: bool
    provider_enabled: bool
    updated_at: datetime | None

    @property
    def search_available(self) -> bool:
        return (
            self.enabled
            and self.search_enabled
            and self.provider_enabled
            and self.provider_configured
        )

    @property
    def fetch_available(self) -> bool:
        return self.enabled and self.fetch_enabled


def credential_reference(provider: str) -> str:
    return f"network-provider:{provider}"


def provider_config(session: Session, provider: str) -> NetworkProviderConfig | None:
    if provider not in PROVIDERS:
        raise NetworkSettingsError(404, "network_provider_not_found", "联网供应商不存在")
    return session.get(NetworkProviderConfig, provider)


def provider_is_configured(config: NetworkProviderConfig | None) -> bool:
    return bool(config and config.credential_ref and read_secret(config.credential_ref))


def update_provider_config(
    session: Session,
    provider: str,
    body: NetworkProviderUpdate,
) -> NetworkProviderConfig:
    config = provider_config(session, provider)
    if config is None:
        config = NetworkProviderConfig(provider=provider, enabled=body.enabled)
        session.add(config)
    config.enabled = body.enabled
    if body.clear_api_key:
        delete_secret(config.credential_ref)
        config.credential_ref = None
    elif body.api_key:
        reference = credential_reference(provider)
        save_secret(reference, body.api_key.strip())
        config.credential_ref = reference
    config.updated_at = utcnow()
    session.flush()
    return config


def _settings_payload(
    *,
    enabled: bool,
    search_enabled: bool,
    fetch_enabled: bool,
    search_provider: str,
    search_mode: str,
    safe_search: str,
    blocked_domains: list[str] | tuple[str, ...],
) -> dict[str, object]:
    return {
        "enabled": enabled,
        "search_enabled": search_enabled,
        "fetch_enabled": fetch_enabled,
        "search_provider": search_provider,
        "search_mode": search_mode,
        "safe_search": safe_search,
        "blocked_domains": list(blocked_domains),
    }


def settings_sha256(payload: dict[str, object]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_project_network(session: Session, project_id: str) -> ProjectNetworkSnapshot:
    project = session.get(Project, project_id)
    if not project:
        raise NetworkSettingsError(404, "project_not_found", "项目不存在")
    row = session.get(ProjectNetworkSettings, project_id)
    if row is None:
        payload = _settings_payload(
            enabled=False,
            search_enabled=True,
            fetch_enabled=True,
            search_provider="tavily",
            search_mode="balanced",
            safe_search="moderate",
            blocked_domains=[],
        )
        provider = provider_config(session, "tavily")
        return ProjectNetworkSnapshot(
            **{**payload, "blocked_domains": tuple(payload["blocked_domains"])},
            sha256=settings_sha256(payload),
            provider_configured=provider_is_configured(provider),
            provider_enabled=bool(provider and provider.enabled),
            updated_at=None,
        )
    blocked_domains = json.loads(row.blocked_domains_json)
    payload = _settings_payload(
        enabled=row.enabled,
        search_enabled=row.search_enabled,
        fetch_enabled=row.fetch_enabled,
        search_provider=row.search_provider,
        search_mode=row.search_mode,
        safe_search=row.safe_search,
        blocked_domains=blocked_domains,
    )
    provider = provider_config(session, row.search_provider)
    return ProjectNetworkSnapshot(
        **{**payload, "blocked_domains": tuple(blocked_domains)},
        sha256=settings_sha256(payload),
        provider_configured=provider_is_configured(provider),
        provider_enabled=bool(provider and provider.enabled),
        updated_at=row.updated_at,
    )


def update_project_network(
    session: Session,
    project_id: str,
    body: ProjectNetworkUpdate,
) -> ProjectNetworkSnapshot:
    current = load_project_network(session, project_id)
    if body.expected_sha256 != current.sha256:
        raise NetworkSettingsError(409, "network_settings_conflict", "联网设置已被更新，请刷新后重试")
    try:
        blocked_domains = normalize_domains(body.blocked_domains)
    except DomainPolicyError as exc:
        raise NetworkSettingsError(422, "invalid_blocked_domain", str(exc)) from exc
    row = session.get(ProjectNetworkSettings, project_id)
    if row is None:
        row = ProjectNetworkSettings(project_id=project_id)
        session.add(row)
    row.enabled = body.enabled
    row.search_enabled = body.search_enabled
    row.fetch_enabled = body.fetch_enabled
    row.search_provider = body.search_provider
    row.search_mode = body.search_mode
    row.safe_search = body.safe_search
    row.blocked_domains_json = json.dumps(blocked_domains, ensure_ascii=False)
    row.updated_at = utcnow()
    session.flush()
    return load_project_network(session, project_id)
