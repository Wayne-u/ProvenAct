from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ...persistence.database import get_session
from .schemas import (
    NetworkProviderRead,
    NetworkProviderUpdate,
    ProjectNetworkRead,
    ProjectNetworkUpdate,
)
from .service import (
    PROVIDERS,
    NetworkSettingsError,
    ProjectNetworkSnapshot,
    load_project_network,
    provider_config,
    provider_is_configured,
    update_project_network,
    update_provider_config,
)

router = APIRouter(tags=["network"])


def _raise_http(exc: NetworkSettingsError) -> None:
    raise HTTPException(exc.status_code, {"code": exc.code, "message": str(exc)}) from exc


def _provider_read(session: Session, provider: str) -> NetworkProviderRead:
    config = provider_config(session, provider)
    return NetworkProviderRead(
        provider=provider,
        display_name=PROVIDERS[provider],
        enabled=bool(config and config.enabled),
        configured=provider_is_configured(config),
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
