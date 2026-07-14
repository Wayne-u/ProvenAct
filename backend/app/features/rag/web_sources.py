from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import HTTPException

from ...core.config import get_settings


async def assert_public_web_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise HTTPException(422, "只支持有效的 HTTP/HTTPS URL")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        addresses = await asyncio.to_thread(
            socket.getaddrinfo, parsed.hostname, port, type=socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise HTTPException(422, "无法解析网页域名") from exc
    try:
        ipaddress.ip_address(parsed.hostname)
        literal_ip = True
    except ValueError:
        literal_ip = False
    proxy_fake_ip = ipaddress.ip_network("198.18.0.0/15")
    if not addresses or any(
        not (ip.is_global or (not literal_ip and ip in proxy_fake_ip))
        for item in addresses
        if (ip := ipaddress.ip_address(item[4][0]))
    ):
        raise HTTPException(422, "禁止导入本机或内网地址")


async def download_public_page(url: str) -> tuple[bytes, str, str]:
    limit = get_settings().max_upload_mb * 1024 * 1024
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; LocalRAG/1.0; +https://localhost)",
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
    }
    try:
        async with httpx.AsyncClient(
            timeout=30, follow_redirects=False, headers=headers
        ) as client:
            for _ in range(6):
                await assert_public_web_url(url)
                async with client.stream("GET", url) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise HTTPException(422, "网页重定向无效")
                        url = urljoin(url, location)
                        continue
                    response.raise_for_status()
                    mime_type = response.headers.get("content-type", "text/html").split(
                        ";", 1
                    )[0]
                    if mime_type not in {"text/html", "application/xhtml+xml", "text/plain"}:
                        raise HTTPException(422, f"该 URL 不是可导入的网页（{mime_type}）")
                    chunks = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > limit:
                            raise HTTPException(413, "网页内容过大")
                        chunks.append(chunk)
                    return b"".join(chunks), str(response.url), mime_type
            raise HTTPException(422, "网页重定向次数过多")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(422, f"网页返回 HTTP {exc.response.status_code}，无法抓取") from exc
    except httpx.RequestError as exc:
        raise HTTPException(502, f"网页连接失败：{exc.__class__.__name__}") from exc
