import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.features.chat.runs.models import ConversationRun
from app.features.network.models import NetworkProviderConfig
from app.features.network.runtime import parse_run_network_snapshot
from app.features.network.runtime import RunNetworkSnapshot
from app.features.network.search_providers import (
    BraveSearchProvider,
    SearchProviderError,
    SearchRequest,
    TavilySearchProvider,
    SearchHit,
    SearchResponse,
)
from app.features.tools.web_search import network_tools, web_search_tool
from app.main import app
from app.persistence.database import SessionLocal
from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.errors import ToolFailure
from tests.api_client import authenticate, create_project


@pytest.mark.asyncio
async def test_network_tools_remain_visible_when_project_network_is_disabled():
    specs = {spec.name: spec for spec in network_tools(RunNetworkSnapshot())}
    available = {
        spec.name: spec
        for spec in network_tools(
            RunNetworkSnapshot(
                enabled=True,
                search_enabled=True,
                fetch_enabled=True,
                credential_ref="network-provider:tavily",
                provider_enabled=True,
                provider_configured=True,
            )
        )
    }

    assert set(specs) == {"web_search", "web_fetch"}
    assert [spec.definition() for spec in specs.values()] == [
        spec.definition() for spec in available.values()
    ]
    assert "当前 Run 不可执行" not in specs["web_search"].description
    assert "当前 Run 不可执行" not in specs["web_fetch"].description

    with pytest.raises(ToolFailure) as search_failure:
        await specs["web_search"].handler(
            ToolContext("run"),
            specs["web_search"].validate({"query": "agent runtimes"}),
        )
    with pytest.raises(ToolFailure) as fetch_failure:
        await specs["web_fetch"].handler(
            ToolContext("run", "call"),
            specs["web_fetch"].validate({"url": "https://example.com"}),
        )

    assert search_failure.value.code == "CAPABILITY_UNAVAILABLE"
    assert search_failure.value.retryable is False
    assert fetch_failure.value.code == "CAPABILITY_UNAVAILABLE"
    assert fetch_failure.value.retryable is False


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_name", ["tavily", "brave"])
async def test_search_provider_contract_maps_requests_and_results(provider_name: str):
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        if provider_name == "tavily":
            captured["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "response_time": 0.3,
                    "results": [
                        {
                            "title": "Invalid",
                            "url": "https://example.com:bad/page",
                            "content": "Must be ignored",
                        },
                        {
                            "title": "Result",
                            "url": "https://Example.com/page?utm_source=test&id=4#part",
                            "content": "Summary",
                            "score": 0.9,
                            "published_date": "2026-07-26",
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "web": {
                    "results": [
                        {
                            "title": "Invalid",
                            "url": "https://example.com:bad/page",
                            "description": "Must be ignored",
                        },
                        {
                            "title": "Result",
                            "url": "https://example.com/page?id=4",
                            "description": "Summary",
                            "age": "1 day ago",
                        }
                    ]
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = (
            TavilySearchProvider(client)
            if provider_name == "tavily"
            else BraveSearchProvider(client)
        )
        response = await provider.search(
            SearchRequest(
                query="agent tools",
                freshness="week",
                max_results=4,
                include_domains=("example.com",),
                search_mode="deep",
                safe_search="strict",
            ),
            "secret-value",
        )

    request = captured["request"]
    assert isinstance(request, httpx.Request)
    assert response.provider == provider_name
    assert response.hits[0].canonical_url == "https://example.com/page?id=4"
    assert response.hits[0].domain == "example.com"
    if provider_name == "tavily":
        assert request.headers["authorization"] == "Bearer secret-value"
        assert captured["body"] == {
            "query": "agent tools",
            "topic": "general",
            "search_depth": "advanced",
            "max_results": 4,
            "include_answer": False,
            "include_raw_content": False,
            "include_images": False,
            "safe_search": True,
            "time_range": "week",
            "include_domains": ["example.com"],
        }
    else:
        assert request.headers["x-subscription-token"] == "secret-value"
        assert request.url.params["q"] == "agent tools site:example.com"
        assert request.url.params["freshness"] == "pw"
        assert request.url.params["extra_snippets"] == "true"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 429])
async def test_search_provider_surfaces_http_errors_without_fallback(status: int):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(status))
    ) as client:
        with pytest.raises(SearchProviderError) as raised:
            await TavilySearchProvider(client).search(SearchRequest(query="test"), "bad-key")
    assert raised.value.status_code == status
    assert str(status) in str(raised.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("safe_search", "expected"),
    [
        ("moderate", None),
        ("off", False),
        ("strict", True),
    ],
)
async def test_tavily_maps_safe_search_without_requiring_enterprise_by_default(
    safe_search: str,
    expected: bool | None,
):
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"results": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await TavilySearchProvider(client).search(
            SearchRequest(query="test", safe_search=safe_search),
            "secret-value",
        )

    if expected is None:
        assert "safe_search" not in captured
    else:
        assert captured["safe_search"] is expected


@pytest.mark.asyncio
async def test_web_search_rejects_secrets_and_filters_project_domains(monkeypatch):
    class Provider:
        async def search(self, _request, _api_key):
            return SearchResponse(
                provider="tavily",
                hits=(
                    SearchHit("Allowed", "https://example.com/page", "example.com", "Text"),
                    SearchHit("Blocked", "https://ads.example.org/page", "ads.example.org", "Ad"),
                ),
            )

    snapshot = RunNetworkSnapshot(
        enabled=True,
        search_enabled=True,
        search_provider="tavily",
        credential_ref="network-provider:tavily",
        provider_enabled=True,
        provider_configured=True,
        blocked_domains=("example.org",),
        policy_hash="a" * 64,
    )
    monkeypatch.setattr("app.features.tools.web_search.read_secret", lambda _ref: "secret")
    monkeypatch.setattr("app.features.tools.web_search.search_provider", lambda _name: Provider())
    spec = web_search_tool(snapshot)
    with pytest.raises(ToolFailure, match="Token"):
        await spec.handler(
            ToolContext("run"),
            spec.validate({"query": "Bearer abcdefghijklmnopqrstuvwxyz"}),
        )
    result = await spec.handler(
        ToolContext("run"),
        spec.validate({"query": "agent"}),
    )
    assert [item["domain"] for item in result.data["results"]] == ["example.com"]
    assert result.citations[0]["source_type"] == "web"


def test_run_freezes_network_tool_snapshot(tmp_path: Path, monkeypatch):
    secrets: dict[str, str] = {}
    monkeypatch.setattr(
        "app.features.network.service.save_secret",
        lambda reference, value: secrets.__setitem__(reference, value),
    )
    monkeypatch.setattr(
        "app.features.network.service.read_secret",
        lambda reference: secrets.get(reference or "", ""),
    )
    with TestClient(app) as client:
        authenticate(client)
        project = create_project(client, tmp_path / "network-run-project")
        client.put(
            "/api/network/providers/tavily",
            json={"enabled": True, "api_key": "tvly-test-secret"},
        )
        current = client.get(f"/api/projects/{project['id']}/network").json()
        enabled = client.put(
            f"/api/projects/{project['id']}/network",
            json={
                **{
                    key: current[key]
                    for key in (
                        "search_enabled",
                        "fetch_enabled",
                        "search_provider",
                        "search_mode",
                        "safe_search",
                        "blocked_domains",
                    )
                },
                "enabled": True,
                "expected_sha256": current["sha256"],
            },
        ).json()
        conversation = client.post(
            f"/api/projects/{project['id']}/conversations",
            json={},
        ).json()
        accepted = client.post(
            f"/api/conversations/{conversation['id']}/runs",
            json={"content": "搜索最新资料"},
        )
        assert accepted.status_code == 202
        run_id = accepted.json()["run"]["id"]
        client.put(
            f"/api/projects/{project['id']}/network",
            json={
                "enabled": False,
                "search_enabled": True,
                "fetch_enabled": True,
                "search_provider": "brave",
                "search_mode": "balanced",
                "safe_search": "moderate",
                "blocked_domains": [],
                "expected_sha256": enabled["sha256"],
            },
        )

    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        snapshot = parse_run_network_snapshot(run.network_snapshot_json)
        assert snapshot.search_provider == "tavily"
        assert snapshot.search_available is True
        assert run.network_policy_hash == snapshot.policy_hash
        assert {tool.name for tool in network_tools(snapshot)} == {
            "web_search",
            "web_fetch",
        }
        config = session.get(NetworkProviderConfig, "tavily")
        if config:
            session.delete(config)
            session.commit()
