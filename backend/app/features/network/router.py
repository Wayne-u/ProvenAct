from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ...persistence.database import get_session
from .schemas import (
    NetworkProviderRead,
    NetworkProviderSecretRead,
    NetworkProviderTestRead,
    NetworkProviderUpdate,
    ProjectNetworkRead,
    ProjectNetworkUpdate,
)
from ...core.credentials import read_secret
from .search_providers import SearchProviderError, SearchRequest, search_provider
from .service import (
    PROVIDERS,
    NetworkSettingsError,
    ProjectNetworkSnapshot,
    load_project_network,
    provider_config,
    update_project_network,
    update_provider_config,
)

router = APIRouter(tags=["network"])


def _raise_http(exc: NetworkSettingsError) -> None:
    raise HTTPException(exc.status_code, {"code": exc.code, "message": str(exc)}) from exc


def _provider_read(session: Session, provider: str) -> NetworkProviderRead:
    config = provider_config(session, provider)
    api_key = read_secret(config.credential_ref if config else None)
    return NetworkProviderRead(
        provider=provider,
        display_name=PROVIDERS[provider],
        enabled=bool(config and config.enabled),
        configured=bool(api_key),
        api_key_length=len(api_key),
        updated_at=config.updated_at if config else None,
    )


def _project_read(snapshot: ProjectNetworkSnapshot) -> ProjectNetworkRead:
    return ProjectNetworkRead(
        enabled=snapshot.enabled,
        search_enabled=snapshot.search_enabled,
        fetch_enabled=snapshot.fetch_enabled,
        search_provider=snapshot.search_provider,
        search_mode=snapshot.search_mode,
        safe_search=snapshot.safe_search,
        blocked_domains=list(snapshot.blocked_domains),
        sha256=snapshot.sha256,
        provider_configured=snapshot.provider_configured,
        provider_enabled=snapshot.provider_enabled,
        search_available=snapshot.search_available,
        fetch_available=snapshot.fetch_available,
        updated_at=snapshot.updated_at,
    )


@router.get("/network/providers", response_model=list[NetworkProviderRead])
def get_network_providers(session: Session = Depends(get_session)) -> list[NetworkProviderRead]:
    return [_provider_read(session, provider) for provider in PROVIDERS]


@router.put("/network/providers/{provider}", response_model=NetworkProviderRead)
def put_network_provider(
    provider: str,
    body: NetworkProviderUpdate,
    session: Session = Depends(get_session),
) -> NetworkProviderRead:
    try:
        update_provider_config(session, provider, body)
    except NetworkSettingsError as exc:
        _raise_http(exc)
    session.commit()
    return _provider_read(session, provider)


@router.get(
    "/network/providers/{provider}/api-key",
    response_model=NetworkProviderSecretRead,
)
def get_network_provider_api_key(
    provider: str,
    session: Session = Depends(get_session),
) -> NetworkProviderSecretRead:
    try:
        config = provider_config(session, provider)
    except NetworkSettingsError as exc:
        _raise_http(exc)
    api_key = read_secret(config.credential_ref if config else None)
    if not api_key:
        raise HTTPException(404, "API Key 尚未配置")
    return NetworkProviderSecretRead(api_key=api_key)


@router.post(
    "/network/providers/{provider}/test",
    response_model=NetworkProviderTestRead,
)
async def test_network_provider(
    provider: str,
    session: Session = Depends(get_session),
) -> NetworkProviderTestRead:
    try:
        config = provider_config(session, provider)
    except NetworkSettingsError as exc:
        _raise_http(exc)
    api_key = read_secret(config.credential_ref if config else None)
    if not api_key:
        raise HTTPException(409, "请先配置 API Key")
    started = time.perf_counter()
    try:
        response = await search_provider(provider).search(
            SearchRequest(query="OpenAI", max_results=1),
            api_key,
        )
    except SearchProviderError as exc:
        raise HTTPException(
            exc.status_code,
            {"code": exc.code, "message": str(exc)},
        ) from exc
    return NetworkProviderTestRead(
        ok=True,
        provider=provider,
        latency_ms=round((time.perf_counter() - started) * 1000),
        result_count=len(response.hits),
    )


@router.get("/projects/{project_id}/network", response_model=ProjectNetworkRead)
def get_project_network(
    project_id: str,
    session: Session = Depends(get_session),
) -> ProjectNetworkRead:
    try:
        return _project_read(load_project_network(session, project_id))
    except NetworkSettingsError as exc:
        _raise_http(exc)


@router.put("/projects/{project_id}/network", response_model=ProjectNetworkRead)
def put_project_network(
    project_id: str,
    body: ProjectNetworkUpdate,
    session: Session = Depends(get_session),
) -> ProjectNetworkRead:
    try:
        snapshot = update_project_network(session, project_id, body)
    except NetworkSettingsError as exc:
        _raise_http(exc)
    session.commit()
    return _project_read(snapshot)
