import os

import pytest

from app.features.network.downloader import download_public_url
from app.features.network.search_providers import (
    BraveSearchProvider,
    SearchRequest,
    TavilySearchProvider,
)


LIVE_ENABLED = os.getenv("NETWORK_LIVE_SMOKE") == "1" and bool(
    os.getenv("TAVILY_API_KEY") or os.getenv("BRAVE_API_KEY")
)

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        not LIVE_ENABLED,
        reason="set NETWORK_LIVE_SMOKE=1 and a provider test key",
    ),
]


@pytest.mark.asyncio
async def test_live_tavily_search():
    api_key = os.getenv("TAVILY_API_KEY", "")
    if not api_key:
        pytest.skip("TAVILY_API_KEY is not configured")
    response = await TavilySearchProvider().search(
        SearchRequest(query="Python programming language", max_results=2),
        api_key,
    )
    assert response.provider == "tavily"
    assert response.hits


@pytest.mark.asyncio
async def test_live_brave_search():
    api_key = os.getenv("BRAVE_API_KEY", "")
    if not api_key:
        pytest.skip("BRAVE_API_KEY is not configured")
    response = await BraveSearchProvider().search(
        SearchRequest(query="Python programming language", max_results=2),
        api_key,
    )
    assert response.provider == "brave"
    assert response.hits


@pytest.mark.asyncio
async def test_live_public_https_fetch():
    response = await download_public_url(
        "https://example.com/",
        accepted_mime_types=frozenset({"text/html"}),
    )
    assert response.status_code == 200
    assert response.mime_type == "text/html"
    assert b"Example Domain" in response.content
