from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

SearchTopic = Literal["general", "news"]
SearchFreshness = Literal["none", "day", "week", "month", "year"]


class SearchProviderError(RuntimeError):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


@dataclass(frozen=True)
class SearchRequest:
    query: str
    topic: SearchTopic = "general"
    freshness: SearchFreshness = "none"
    max_results: int = 5
    include_domains: tuple[str, ...] = ()
    exclude_domains: tuple[str, ...] = ()
    search_mode: str = "balanced"
    safe_search: str = "moderate"


@dataclass(frozen=True)
class SearchHit:
    title: str
    canonical_url: str
    domain: str
    snippet: str
    score: float | None = None
    published_at: str | None = None


@dataclass(frozen=True)
class SearchResponse:
    provider: str
    hits: tuple[SearchHit, ...]
    elapsed_seconds: float | None = None


class SearchProviderAdapter(Protocol):
    name: str

    async def search(self, request: SearchRequest, api_key: str) -> SearchResponse: ...


TRACKING_PARAMETERS = {"fbclid", "gclid", "dclid", "msclkid"}


def canonicalize_web_url(url: str) -> str:
    parsed = urlsplit(url)
    filtered_query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in TRACKING_PARAMETERS
    ]
    host = (parsed.hostname or "").rstrip(".").lower()
    port = parsed.port
    default_port = (parsed.scheme == "https" and port == 443) or (
        parsed.scheme == "http" and port == 80
    )
    netloc = host if not port or default_port else f"{host}:{port}"
    return urlunsplit(
        (
            parsed.scheme.lower(),
            netloc,
            parsed.path or "/",
            urlencode(filtered_query, doseq=True),
            "",
        )
    )


def _hit(
    *,
    title: object,
    url: object,
    snippet: object,
    score: object = None,
    published_at: object = None,
) -> SearchHit | None:
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.username or parsed.password:
            return None
        canonical_url = canonicalize_web_url(url)
        domain = urlsplit(canonical_url).hostname or ""
    except ValueError:
        return None
    if not domain:
        return None
    return SearchHit(
        title=str(title or domain).strip()[:500],
        canonical_url=canonical_url,
        domain=domain,
        snippet=str(snippet or "").strip()[:1_200],
        score=float(score) if isinstance(score, (int, float)) else None,
        published_at=str(published_at).strip()[:100] if published_at else None,
    )


async def _json_response(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    **kwargs: object,
) -> dict:
    try:
        response = await client.request(method, url, **kwargs)
    except httpx.TimeoutException as exc:
        raise SearchProviderError(504, "search_timeout", "搜索供应商请求超时") from exc
    except httpx.RequestError as exc:
        raise SearchProviderError(502, "search_connection_failed", "搜索供应商连接失败") from exc
    if response.status_code >= 400:
        raise SearchProviderError(
            response.status_code,
            "search_provider_error",
            f"搜索供应商返回 HTTP {response.status_code}",
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise SearchProviderError(502, "invalid_search_response", "搜索供应商返回了无效 JSON") from exc
    if not isinstance(payload, dict):
        raise SearchProviderError(502, "invalid_search_response", "搜索供应商响应结构无效")
    return payload


class TavilySearchProvider:
    name = "tavily"
    endpoint = "https://api.tavily.com/search"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def search(self, request: SearchRequest, api_key: str) -> SearchResponse:
        body: dict[str, object] = {
            "query": request.query,
            "topic": request.topic,
            "search_depth": "advanced" if request.search_mode == "deep" else "basic",
            "max_results": request.max_results,
            "include_answer": False,
            "include_raw_content": False,
            "include_images": False,
        }
        if request.safe_search == "strict":
            body["safe_search"] = True
        elif request.safe_search == "off":
            body["safe_search"] = False
        if request.freshness != "none":
            body["time_range"] = request.freshness
        if request.include_domains:
            body["include_domains"] = list(request.include_domains)
        if request.exclude_domains:
            body["exclude_domains"] = list(request.exclude_domains)
        owned_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=20)
        try:
            payload = await _json_response(
                client,
                "POST",
                self.endpoint,
                headers={"Authorization": f"Bearer {api_key}"},
                json=body,
            )
        finally:
            if owned_client:
                await client.aclose()
        results = payload.get("results")
        if not isinstance(results, list):
            raise SearchProviderError(502, "invalid_search_response", "Tavily 响应缺少 results")
        hits = tuple(
            hit
            for item in results
            if isinstance(item, dict)
            and (
                hit := _hit(
                    title=item.get("title"),
                    url=item.get("url"),
                    snippet=item.get("content"),
                    score=item.get("score"),
                    published_at=item.get("published_date"),
                )
            )
        )
        elapsed = payload.get("response_time")
        return SearchResponse(
            provider=self.name,
            hits=hits[: request.max_results],
            elapsed_seconds=float(elapsed) if isinstance(elapsed, (int, float)) else None,
        )


class BraveSearchProvider:
    name = "brave"
    endpoint = "https://api.search.brave.com/res/v1/web/search"
    freshness = {"day": "pd", "week": "pw", "month": "pm", "year": "py"}

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    @staticmethod
    def _query(request: SearchRequest) -> str:
        suffixes = [
            *(f"site:{domain}" for domain in request.include_domains),
            *(f"-site:{domain}" for domain in request.exclude_domains),
        ]
        query = " ".join([request.query, *suffixes])
        if len(query) > 400 or len(query.split()) > 50:
            raise SearchProviderError(
                422,
                "search_query_too_long",
                "Brave 查询与域名限制合并后超过 400 字符或 50 个词",
            )
        return query

    async def search(self, request: SearchRequest, api_key: str) -> SearchResponse:
        params: dict[str, object] = {
            "q": self._query(request),
            "count": request.max_results,
            "safesearch": request.safe_search,
            "extra_snippets": request.search_mode == "deep",
            "result_filter": "news" if request.topic == "news" else "web",
        }
        if request.freshness != "none":
            params["freshness"] = self.freshness[request.freshness]
        owned_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=20)
        try:
            payload = await _json_response(
                client,
                "GET",
                self.endpoint,
                headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
                params=params,
            )
        finally:
            if owned_client:
                await client.aclose()
        result_group = payload.get("news" if request.topic == "news" else "web")
        results = result_group.get("results") if isinstance(result_group, dict) else None
        if not isinstance(results, list):
            raise SearchProviderError(502, "invalid_search_response", "Brave 响应缺少 results")
        hits = tuple(
            hit
            for item in results
            if isinstance(item, dict)
            and (
                hit := _hit(
                    title=item.get("title"),
                    url=item.get("url"),
                    snippet=item.get("description")
                    or " ".join(item.get("extra_snippets") or []),
                    published_at=item.get("age") or item.get("page_age"),
                )
            )
        )
        return SearchResponse(provider=self.name, hits=hits[: request.max_results])


def search_provider(provider: str, client: httpx.AsyncClient | None = None) -> SearchProviderAdapter:
    if provider == "tavily":
        return TavilySearchProvider(client)
    if provider == "brave":
        return BraveSearchProvider(client)
    raise SearchProviderError(404, "search_provider_not_found", "搜索供应商不存在")
