import asyncio
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.features.network import downloader
from app.features.network.domains import DomainPolicyError, host_is_blocked, normalize_domains
from app.features.network.models import NetworkProviderConfig
from app.features.network.search_providers import SearchResponse
from app.main import app
from app.persistence.database import SessionLocal
from tests.api_client import authenticate, create_project


def test_domain_policy_normalizes_idna_and_blocks_subdomains():
    assert normalize_domains(["例子.测试", "Example.COM"]) == [
        "example.com",
        "xn--fsqu00a.xn--0zwm56d",
    ]
    assert host_is_blocked("api.example.com", ["example.com"])
    with pytest.raises(DomainPolicyError):
        normalize_domains(["https://example.com"])
    with pytest.raises(DomainPolicyError):
        normalize_domains(["*.example.com"])
    with pytest.raises(DomainPolicyError):
        normalize_domains(["example.com", "EXAMPLE.COM"])
    with pytest.raises(DomainPolicyError):
        normalize_domains(["127.0.0.1"])


def test_network_configuration_lists_safely_and_reveals_key_explicitly(
    tmp_path: Path,
    monkeypatch,
):
    secrets: dict[str, str] = {}
    monkeypatch.setattr(
        "app.features.network.service.save_secret",
        lambda reference, value: secrets.__setitem__(reference, value),
    )
    monkeypatch.setattr(
        "app.features.network.service.read_secret",
        lambda reference: secrets.get(reference or "", ""),
    )
    monkeypatch.setattr(
        "app.features.network.service.delete_secret",
        lambda reference: secrets.pop(reference or "", None),
    )
    monkeypatch.setattr(
        "app.features.network.router.read_secret",
        lambda reference: secrets.get(reference or "", ""),
    )

    class Provider:
        async def search(self, _request, _api_key):
            return SearchResponse(provider="tavily", hits=())

    monkeypatch.setattr(
        "app.features.network.router.search_provider",
        lambda _provider: Provider(),
    )
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "network-project")
        providers = client.get("/api/network/providers")
        assert providers.status_code == 200
        assert [item["provider"] for item in providers.json()] == ["tavily", "brave"]
        saved = client.put(
            "/api/network/providers/tavily",
            json={"enabled": True, "api_key": "tvly-secret", "clear_api_key": False},
        )
        assert saved.status_code == 200
        assert saved.json()["configured"] is True
        assert saved.json()["api_key_length"] == len("tvly-secret")
        assert "tvly-secret" not in saved.text
        revealed = client.get("/api/network/providers/tavily/api-key")
        assert revealed.status_code == 200
        assert revealed.json() == {"api_key": "tvly-secret"}
        tested = client.post("/api/network/providers/tavily/test")
        assert tested.status_code == 200
        assert tested.json()["provider"] == "tavily"

        initial = client.get(f"/api/projects/{project['id']}/network").json()
        assert initial["enabled"] is True
        assert initial["provider_configured"] is True
        updated = client.put(
            f"/api/projects/{project['id']}/network",
            json={
                "enabled": True,
                "search_enabled": True,
                "fetch_enabled": True,
                "search_provider": "tavily",
                "search_mode": "deep",
                "safe_search": "strict",
                "blocked_domains": ["Example.com"],
                "expected_sha256": initial["sha256"],
            },
        )
        assert updated.status_code == 200
        assert updated.json()["blocked_domains"] == ["example.com"]
        assert updated.json()["search_available"] is True
        conflict = client.put(
            f"/api/projects/{project['id']}/network",
            json={
                "enabled": False,
                "search_enabled": True,
                "fetch_enabled": True,
                "search_provider": "tavily",
                "search_mode": "balanced",
                "safe_search": "moderate",
                "blocked_domains": [],
                "expected_sha256": initial["sha256"],
            },
        )
        assert conflict.status_code == 409

        cleared = client.put(
            "/api/network/providers/tavily",
            json={"enabled": False, "clear_api_key": True},
        )
        assert cleared.json()["configured"] is False

    with SessionLocal() as session:
        config = session.get(NetworkProviderConfig, "tavily")
        if config:
            session.delete(config)
            session.commit()


def test_public_downloader_rechecks_redirect_and_bounds_response(monkeypatch):
    async def public_host(_host: str, _port: int):
        return (downloader.ipaddress.ip_address("93.184.216.34"),)

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "https://example.org/final"})
        return httpx.Response(
            200,
            headers={"content-type": "text/plain", "content-length": "5"},
            content=b"hello",
        )

    real_client = httpx.AsyncClient
    monkeypatch.setattr(downloader, "resolve_host", public_host)
    monkeypatch.setattr(
        downloader.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    result = asyncio.run(
        downloader.download_public_url(
            "https://example.com/start",
            accepted_mime_types=frozenset({"text/plain"}),
        )
    )
    assert result.content == b"hello"
    assert result.final_url == "https://example.org/final"
    assert calls == ["https://example.com/start", "https://example.org/final"]


def test_public_url_rejects_any_private_dns_result_and_direct_proxy_ip(monkeypatch):
    async def mixed_host(_host: str, _port: int):
        return (
            downloader.ipaddress.ip_address("93.184.216.34"),
            downloader.ipaddress.ip_address("10.0.0.7"),
        )

    monkeypatch.setattr(downloader, "resolve_host", mixed_host)
    with pytest.raises(downloader.WebAccessError, match="内网"):
        asyncio.run(downloader.assert_public_web_url("https://example.com"))
    with pytest.raises(downloader.WebAccessError, match="保留地址"):
        asyncio.run(downloader.assert_public_web_url("http://198.18.0.1"))


def test_public_downloader_rejects_redirect_into_private_network(monkeypatch):
    async def resolve(host: str, _port: int):
        address = "10.0.0.7" if host == "internal.example" else "93.184.216.34"
        return (downloader.ipaddress.ip_address(address),)

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(
            302,
            headers={"location": "http://internal.example/private"},
        )

    real_client = httpx.AsyncClient
    monkeypatch.setattr(downloader, "resolve_host", resolve)
    monkeypatch.setattr(
        downloader.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    with pytest.raises(downloader.WebAccessError, match="内网"):
        asyncio.run(downloader.download_public_url("https://example.com/start"))
    assert calls == ["https://example.com/start"]


@pytest.mark.parametrize(
    ("headers", "content"),
    [
        ({"content-type": "text/plain", "content-length": "6"}, b"small"),
        ({"content-type": "text/plain"}, b"123456"),
    ],
)
def test_public_downloader_enforces_declared_and_streamed_size(
    monkeypatch,
    headers,
    content,
):
    async def public_host(_host: str, _port: int):
        return (downloader.ipaddress.ip_address("93.184.216.34"),)

    def response(_request: httpx.Request) -> httpx.Response:
        if "content-length" in headers:
            return httpx.Response(200, headers=headers, content=content)
        return httpx.Response(200, headers=headers, stream=httpx.ByteStream(content))

    real_client = httpx.AsyncClient
    monkeypatch.setattr(downloader, "resolve_host", public_host)
    monkeypatch.setattr(
        downloader.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(
            transport=httpx.MockTransport(response),
            **kwargs,
        ),
    )
    with pytest.raises(downloader.WebAccessError, match="过大"):
        asyncio.run(
            downloader.download_public_url(
                "https://example.com/file",
                max_bytes=5,
            )
        )
