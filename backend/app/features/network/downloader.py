from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from ...core.config import get_settings
from .domains import host_is_blocked

PROXY_FAKE_IP = ipaddress.ip_network("198.18.0.0/15")
METADATA_HOSTS = {
    "metadata",
    "metadata.google.internal",
    "metadata.azure.internal",
    "instance-data",
}
DEFAULT_ACCEPT = (
    "text/html,application/xhtml+xml,text/markdown,text/plain,application/json,"
    "application/pdf;q=0.9,*/*;q=0.1"
)


class WebAccessError(ValueError):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


@dataclass(frozen=True)
class WebDownload:
    content: bytes
    final_url: str
    mime_type: str
    status_code: int
    content_type: str


def _literal_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


async def resolve_host(host: str, port: int) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
    try:
        addresses = await asyncio.to_thread(
            socket.getaddrinfo,
            host,
            port,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise WebAccessError(422, "web_dns_failed", "无法解析网页域名") from exc
    resolved = tuple(dict.fromkeys(ipaddress.ip_address(item[4][0]) for item in addresses))
    if not resolved:
        raise WebAccessError(422, "web_dns_failed", "无法解析网页域名")
    return resolved


async def assert_public_web_url(
    url: str,
    blocked_domains: tuple[str, ...] | list[str] = (),
) -> None:
    try:
        parsed = urlsplit(url)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise WebAccessError(422, "invalid_web_url", "URL 格式无效") from exc
    host = (parsed.hostname or "").rstrip(".").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        raise WebAccessError(422, "invalid_web_url", "只支持有效的 HTTP/HTTPS URL")
    if parsed.username or parsed.password:
        raise WebAccessError(422, "web_credentials_forbidden", "网页 URL 不能包含认证信息")
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise WebAccessError(422, "private_web_address", "禁止访问本机或内网地址")
    if host in METADATA_HOSTS or host.startswith("metadata."):
        raise WebAccessError(422, "metadata_address_forbidden", "禁止访问云元数据地址")
    if host_is_blocked(host, list(blocked_domains)):
        raise WebAccessError(403, "web_domain_blocked", f"项目已禁止访问域名 {host}")
    literal = _literal_ip(host)
    addresses = (literal,) if literal else await resolve_host(host, port)
    if any(
        not (
            address.is_global
            or (literal is None and isinstance(address, ipaddress.IPv4Address) and address in PROXY_FAKE_IP)
        )
        for address in addresses
    ):
        raise WebAccessError(422, "private_web_address", "禁止访问本机、内网或保留地址")


async def download_public_url(
    url: str,
    *,
    blocked_domains: tuple[str, ...] | list[str] = (),
    accepted_mime_types: frozenset[str] | None = None,
    max_bytes: int | None = None,
) -> WebDownload:
    settings = get_settings()
    limit = max_bytes or settings.web_fetch_max_bytes
    headers = {
        "User-Agent": "LocalRAG/1.0",
        "Accept": DEFAULT_ACCEPT,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
    }
    timeout = httpx.Timeout(
        settings.web_fetch_timeout_seconds,
        connect=settings.web_fetch_connect_timeout_seconds,
    )
    current_url = url
    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            headers=headers,
            verify=True,
            trust_env=True,
        ) as client:
            for redirect_count in range(settings.web_fetch_max_redirects + 1):
                await assert_public_web_url(current_url, blocked_domains)
                async with client.stream("GET", current_url) as response:
                    if response.is_redirect:
                        if redirect_count == settings.web_fetch_max_redirects:
                            raise WebAccessError(
                                422,
                                "web_redirect_limit",
                                "网页重定向次数过多",
                            )
                        location = response.headers.get("location")
                        if not location:
                            raise WebAccessError(422, "invalid_web_redirect", "网页重定向无效")
                        current_url = urljoin(current_url, location)
                        continue
                    if response.status_code >= 400:
                        raise WebAccessError(
                            422,
                            "web_http_error",
                            f"网页返回 HTTP {response.status_code}，无法抓取",
                        )
                    content_type = response.headers.get("content-type", "application/octet-stream")
                    mime_type = content_type.split(";", 1)[0].strip().lower()
                    if accepted_mime_types is not None and mime_type not in accepted_mime_types:
                        raise WebAccessError(
                            422,
                            "unsupported_web_content",
                            f"不支持该网页内容类型（{mime_type}）",
                        )
                    content_length = response.headers.get("content-length")
                    if content_length:
                        try:
                            declared_size = int(content_length)
                        except ValueError as exc:
                            raise WebAccessError(
                                422,
                                "invalid_content_length",
                                "网页 Content-Length 无效",
                            ) from exc
                        if declared_size > limit:
                            raise WebAccessError(413, "web_content_too_large", "网页内容过大")
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > limit:
                            raise WebAccessError(413, "web_content_too_large", "网页内容过大")
                        chunks.append(chunk)
                    return WebDownload(
                        content=b"".join(chunks),
                        final_url=str(response.url),
                        mime_type=mime_type,
                        status_code=response.status_code,
                        content_type=content_type,
                    )
    except WebAccessError:
        raise
    except httpx.TimeoutException as exc:
        raise WebAccessError(504, "web_timeout", "网页连接或读取超时") from exc
    except httpx.RequestError as exc:
        raise WebAccessError(502, "web_connection_failed", "网页连接失败") from exc
    raise WebAccessError(422, "web_redirect_limit", "网页重定向次数过多")
