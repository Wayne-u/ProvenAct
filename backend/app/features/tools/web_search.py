from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ...core.credentials import read_secret
from ...runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolResult,
    ToolSpec,
)
from ...runtime.tools.errors import ToolFailure
from ..network.domains import DomainPolicyError, host_is_blocked, normalize_domains
from ..network.runtime import RunNetworkSnapshot
from ..network.search_providers import SearchProviderError, SearchRequest, search_provider
from ..network.secrets import contains_secret


class WebSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=400)
    topic: Literal["general", "news"] = "general"
    freshness: Literal["none", "day", "week", "month", "year"] = "none"
    max_results: int = Field(default=5, ge=1, le=10)
    include_domains: list[str] = Field(default_factory=list, max_length=10)
    exclude_domains: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("query")
    @classmethod
    def normalize_query(cls, value: str) -> str:
        query = " ".join(value.split())
        if not query:
            raise ValueError("query 不能为空")
        return query

    @field_validator("include_domains", "exclude_domains")
    @classmethod
    def normalize_domain_filters(cls, value: list[str]) -> list[str]:
        try:
            return normalize_domains(value)
        except DomainPolicyError as exc:
            raise ValueError(str(exc)) from exc

    @model_validator(mode="after")
    def validate_domain_filters(self) -> "WebSearchInput":
        if self.include_domains and self.exclude_domains:
            raise ValueError("include_domains 与 exclude_domains 不能同时设置")
        return self


def _content_hash(url: str, title: str, snippet: str) -> str:
    return hashlib.sha256(f"{url}\n{title}\n{snippet}".encode("utf-8")).hexdigest()


def _context_key(value: WebSearchInput, snapshot: RunNetworkSnapshot) -> str:
    arguments = json.dumps(
        value.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return f"web_search:{snapshot.search_provider}:{arguments}"


def _parameters(value: BaseModel) -> list[DisplayField]:
    params = WebSearchInput.model_validate(value)
    fields = [
        DisplayField("查询", params.query),
        DisplayField("主题", "新闻" if params.topic == "news" else "通用"),
        DisplayField("结果上限", str(params.max_results)),
    ]
    if params.freshness != "none":
        fields.append(DisplayField("时间范围", params.freshness))
    if params.include_domains:
        fields.append(DisplayField("限定域名", params.include_domains))
    if params.exclude_domains:
        fields.append(DisplayField("排除域名", params.exclude_domains))
    return fields


def web_search_tool(snapshot: RunNetworkSnapshot) -> ToolSpec:
    async def execute(_context: ToolContext, value: BaseModel) -> ToolResult:
        params = WebSearchInput.model_validate(value)
        unavailable = snapshot.search_unavailable_reason()
        if unavailable:
            raise ToolFailure(
                unavailable,
                code="CAPABILITY_UNAVAILABLE",
                retryable=False,
                details={"capability": "web_search", "configuration": unavailable},
            )
        if contains_secret(params.query):
            raise ToolFailure(
                "查询中疑似包含 API Key、Token 或 JWT，已拒绝发送",
                retryable=False,
            )
        api_key = read_secret(snapshot.credential_ref)
        if not api_key:
            raise ToolFailure(
                "搜索供应商的 API Key 已被清除",
                code="CAPABILITY_UNAVAILABLE",
                retryable=False,
                details={
                    "capability": "web_search",
                    "configuration": "重新配置搜索供应商 API Key",
                },
            )
        requested_excludes = tuple(
            sorted({*params.exclude_domains, *snapshot.blocked_domains})
        )
        request = SearchRequest(
            query=params.query,
            topic=params.topic,
            freshness=params.freshness,
            max_results=params.max_results,
            include_domains=tuple(params.include_domains),
            exclude_domains=requested_excludes,
            search_mode=snapshot.search_mode,
            safe_search=snapshot.safe_search,
        )
        try:
            response = await search_provider(snapshot.search_provider).search(request, api_key)
        except SearchProviderError as exc:
            if exc.status_code == 422:
                raise ToolFailure(str(exc)) from exc
            raise RuntimeError(str(exc)) from exc
        retrieved_at = datetime.now(timezone.utc).isoformat()
        rows: list[dict[str, object]] = []
        citations: list[dict[str, object]] = []
        include_domains = tuple(params.include_domains)
        exclude_domains = tuple(requested_excludes)
        for hit in response.hits:
            host = (urlsplit(hit.canonical_url).hostname or "").lower()
            if host_is_blocked(host, list(exclude_domains)):
                continue
            if include_domains and not host_is_blocked(host, list(include_domains)):
                continue
            content_hash = _content_hash(hit.canonical_url, hit.title, hit.snippet)
            row = {
                "title": hit.title,
                "url": hit.canonical_url,
                "domain": hit.domain,
                "snippet": hit.snippet,
                "score": hit.score,
                "published_at": hit.published_at,
                "content_hash": content_hash,
            }
            rows.append(row)
            citations.append(
                {
                    "source_type": "web",
                    **row,
                    "retrieved_at": retrieved_at,
                    "excerpt": hit.snippet[:900],
                    "locator": hit.canonical_url,
                }
            )
            if len(rows) == params.max_results:
                break
        data = {
            "query": params.query,
            "provider": response.provider,
            "results": rows,
            "result_count": len(rows),
            "elapsed_seconds": response.elapsed_seconds,
        }
        return ToolResult(
            data,
            f"搜索到 {len(rows)} 条网页结果",
            [
                DisplayField("供应商", response.provider),
                DisplayField("结果数量", str(len(rows))),
                DisplayField("主要域名", list(dict.fromkeys(hit["domain"] for hit in rows))[:6]),
            ],
            citations,
            model_payload={
                "query": params.query,
                "provider": response.provider,
                "result_count": len(rows),
                "results": rows,
            },
            context_key=_context_key(params, snapshot),
        )

    unavailable = snapshot.search_unavailable_reason()
    availability = f"当前 Run 不可执行：{unavailable}。" if unavailable else ""
    return ToolSpec(
        name="web_search",
        display_name="搜索网页",
        description=(
            "搜索公开网页并返回可引用的标题、URL 与摘要。适合查找当前或外部信息；"
            "需要阅读正文时再调用 web_fetch。不要在查询中包含密钥或私人数据。"
            f"{availability}"
        ),
        input_model=WebSearchInput,
        handler=execute,
        format_parameters=_parameters,
        result_kind="evidence",
        capabilities=frozenset({"network_read"}),
        concurrency="parallel",
        cache_scope="run",
    )


def network_tools(snapshot: RunNetworkSnapshot) -> list[ToolSpec]:
    from .web_fetch import web_fetch_tool

    return [web_search_tool(snapshot), web_fetch_tool(snapshot)]
