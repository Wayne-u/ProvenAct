from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timezone
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ...ingestion.chunking import token_count
from ...runtime.tools.artifacts import (
    persist_binary_tool_output,
    persist_large_tool_output,
)
from ...runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolResult,
    ToolSpec,
)
from ...runtime.tools.errors import ToolFailure
from ..network.downloader import WebAccessError, download_public_url
from ..network.runtime import RunNetworkSnapshot
from ..network.search_providers import canonicalize_web_url
from ..network.secrets import contains_secret, redact_url, url_has_sensitive_query
from ..network.web_content import (
    ParsedWebContent,
    WebContentError,
    parse_web_content,
    select_web_excerpt,
)

WEB_FETCH_MIME_TYPES = frozenset(
    {
        "text/html",
        "application/xhtml+xml",
        "text/markdown",
        "text/x-markdown",
        "text/plain",
        "application/json",
        "application/pdf",
    }
)
VISIBLE_FETCH_TOKENS = 6_000


class WebFetchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=4_000)
    objective: str = Field(default="", max_length=1_000)

    @field_validator("url", "objective")
    @classmethod
    def strip_value(cls, value: str) -> str:
        return value.strip()


def _parameters(value: BaseModel) -> list[DisplayField]:
    params = WebFetchInput.model_validate(value)
    fields = [DisplayField("URL", redact_url(params.url))]
    if params.objective:
        fields.append(DisplayField("阅读目标", params.objective))
    return fields


def _citation(
    *,
    url: str,
    parsed: ParsedWebContent,
    content_hash: str,
    retrieved_at: str,
    locator: str,
    excerpt: str,
) -> dict[str, object]:
    return {
        "source_type": "web",
        "url": url,
        "title": parsed.title,
        "domain": urlsplit(url).hostname or "",
        "published_at": None,
        "retrieved_at": retrieved_at,
        "content_hash": content_hash,
        "excerpt": excerpt[:900],
        "locator": locator,
    }


def _artifact_call_id(context: ToolContext) -> str:
    if not context.call_id:
        raise RuntimeError("web_fetch 缺少工具调用标识")
    return context.call_id


def _text_result(
    context: ToolContext,
    params: WebFetchInput,
    parsed: ParsedWebContent,
    *,
    requested_url: str,
    final_url: str,
    mime_type: str,
    status_code: int,
    content_hash: str,
) -> ToolResult:
    excerpt, selected = select_web_excerpt(
        parsed,
        params.objective,
        max_tokens=VISIBLE_FETCH_TOKENS,
    )
    retrieved_at = datetime.now(timezone.utc).isoformat()
    citations = [
        _citation(
            url=final_url,
            parsed=parsed,
            content_hash=content_hash,
            retrieved_at=retrieved_at,
            locator=section.locator,
            excerpt=section.text,
        )
        for section in selected[:8]
    ]
    data = {
        "requested_url": redact_url(requested_url),
        "final_url": final_url,
        "status_code": status_code,
        "mime_type": mime_type,
        "title": parsed.title,
        "content_hash": content_hash,
        "retrieved_at": retrieved_at,
        "page_count": parsed.page_count,
        "content": parsed.text,
    }
    serialized = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    artifact_path = (
        persist_large_tool_output(
            context.run_id,
            _artifact_call_id(context),
            data,
            threshold_tokens=VISIBLE_FETCH_TOKENS,
        )
        if token_count(serialized) > VISIBLE_FETCH_TOKENS
        else ""
    )
    fields = [
        DisplayField("页面", parsed.title),
        DisplayField("最终 URL", final_url),
        DisplayField("内容类型", mime_type),
        DisplayField("正文字符", str(len(parsed.text))),
    ]
    if parsed.page_count is not None:
        fields.append(DisplayField("页数", str(parsed.page_count)))
    return ToolResult(
        data,
        f"已读取 {parsed.title}",
        fields,
        citations,
        model_payload={
            "requested_url": redact_url(requested_url),
            "final_url": final_url,
            "status_code": status_code,
            "mime_type": mime_type,
            "title": parsed.title,
            "content_hash": content_hash,
            "page_count": parsed.page_count,
            "content": excerpt,
            "content_truncated": excerpt != parsed.text,
        },
        context_key=(
            f"web_fetch:{final_url}:{content_hash}:"
            f"{hashlib.sha256(params.objective.encode('utf-8')).hexdigest()}"
        ),
        artifact_path=artifact_path,
        artifact_media_type="application/json" if artifact_path else "",
    )


def web_fetch_tool(snapshot: RunNetworkSnapshot) -> ToolSpec:
    async def execute(context: ToolContext, value: BaseModel) -> ToolResult:
        params = WebFetchInput.model_validate(value)
        unavailable = snapshot.fetch_unavailable_reason()
        if unavailable:
            raise ToolFailure(
                unavailable,
                code="CAPABILITY_UNAVAILABLE",
                retryable=False,
                details={"capability": "web_fetch", "configuration": unavailable},
            )
        if contains_secret(params.url) or url_has_sensitive_query(params.url):
            raise ToolFailure(
                "URL 中疑似包含密钥、Token 或认证参数，已拒绝发送",
                retryable=False,
            )
        try:
            download = await download_public_url(
                params.url,
                blocked_domains=snapshot.blocked_domains,
                accepted_mime_types=WEB_FETCH_MIME_TYPES,
            )
        except WebAccessError as exc:
            details = {"web_code": exc.code, "status_code": exc.status_code}
            if exc.code in {"private_web_address", "metadata_address_forbidden"}:
                raise ToolFailure(
                    str(exc),
                    code="WRONG_TRANSPORT",
                    retryable=False,
                    details={
                        **details,
                        "expected_transport": "public_http",
                        "recommended_tool": "shell",
                    },
                ) from exc
            if exc.code == "web_timeout":
                raise ToolFailure(
                    str(exc),
                    code="TIMEOUT",
                    details=details,
                ) from exc
            if exc.status_code < 500:
                raise ToolFailure(str(exc), details=details) from exc
            raise RuntimeError(str(exc)) from exc
        final_url = canonicalize_web_url(download.final_url)
        fallback_title = urlsplit(final_url).hostname or "网页"
        try:
            parsed = await asyncio.to_thread(
                parse_web_content,
                download.content,
                mime_type=download.mime_type,
                content_type=download.content_type,
                fallback_title=fallback_title,
            )
        except WebContentError as exc:
            raise ToolFailure(str(exc)) from exc
        content_hash = hashlib.sha256(download.content).hexdigest()
        if parsed.scanned_pdf:
            artifact_path = persist_binary_tool_output(
                context.run_id,
                _artifact_call_id(context),
                download.content,
                suffix=".pdf",
            )
            data = {
                "requested_url": redact_url(params.url),
                "final_url": final_url,
                "status_code": download.status_code,
                "mime_type": download.mime_type,
                "title": parsed.title,
                "content_hash": content_hash,
                "page_count": parsed.page_count,
                "scanned_pdf": True,
                "message": "PDF 没有可提取的文本层，请下载 Artifact 并导入知识库进行 OCR。",
            }
            return ToolResult(
                data,
                "PDF 没有可提取的文本层",
                [
                    DisplayField("最终 URL", final_url),
                    DisplayField("内容类型", download.mime_type),
                    DisplayField("页数", str(parsed.page_count or 0)),
                    DisplayField("处理建议", "导入知识库进行 OCR"),
                ],
                model_payload=data,
                context_key=f"web_fetch:{final_url}:{content_hash}",
                artifact_path=artifact_path,
                artifact_media_type="application/pdf",
            )
        return _text_result(
            context,
            params,
            parsed,
            requested_url=params.url,
            final_url=final_url,
            mime_type=download.mime_type,
            status_code=download.status_code,
            content_hash=content_hash,
        )

    unavailable = snapshot.fetch_unavailable_reason()
    availability = f"当前 Run 不可执行：{unavailable}。" if unavailable else ""
    return ToolSpec(
        name="web_fetch",
        display_name="读取网页",
        description=(
            "读取一个公开 HTTP/HTTPS 页面、文本或带文本层 PDF。仅发送无认证 GET；"
            "本机或内网服务使用 shell，工作区文件使用 read_file。长正文会保存为 Artifact，"
            f"可用 read_tool_output 继续分页读取。{availability}"
        ),
        input_model=WebFetchInput,
        handler=execute,
        format_parameters=_parameters,
        result_kind="evidence",
        capabilities=frozenset({"network_read"}),
        concurrency="parallel",
        cache_scope="run",
    )
