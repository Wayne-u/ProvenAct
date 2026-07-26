from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit


class DomainPolicyError(ValueError):
    pass


def normalize_domain(value: str) -> str:
    raw = value.strip().rstrip(".")
    if not raw or "://" in raw or any(character in raw for character in "/*@?#\\"):
        raise DomainPolicyError("域名只能包含主机名，不能包含协议、路径或通配符")
    try:
        ipaddress.ip_address(raw)
    except ValueError:
        if ":" in raw:
            raise DomainPolicyError("域名不能包含端口")
    else:
        raise DomainPolicyError("域名黑名单不接受 IP 地址")
    try:
        normalized = raw.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise DomainPolicyError("域名格式无效") from exc
    labels = normalized.split(".")
    if (
        len(normalized) > 253
        or len(labels) < 2
        or any(not label or len(label) > 63 for label in labels)
        or any(label.startswith("-") or label.endswith("-") for label in labels)
        or any(not all(character.isalnum() or character == "-" for character in label) for label in labels)
    ):
        raise DomainPolicyError("域名格式无效")
    return normalized


def normalize_domains(values: list[str]) -> list[str]:
    normalized = [normalize_domain(value) for value in values]
    if len(normalized) != len(set(normalized)):
        raise DomainPolicyError("域名黑名单不能包含重复项")
    return sorted(normalized)


def host_is_blocked(host: str, blocked_domains: list[str]) -> bool:
    normalized = host.rstrip(".").encode("idna").decode("ascii").lower()
    return any(normalized == domain or normalized.endswith("." + domain) for domain in blocked_domains)


def hostname_from_url(url: str) -> str:
    return (urlsplit(url).hostname or "").rstrip(".").lower()
