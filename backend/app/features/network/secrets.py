from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SECRET_PATTERN = re.compile(
    r"(?i)(?:"
    r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}"
    r"|(?:sk|tvly|gh[pousr])[-_][A-Za-z0-9_-]{16,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r")"
)
SENSITIVE_QUERY_KEYS = re.compile(
    r"(?i)(?:^|_)(?:api_?key|token|access_?token|auth|password|secret|credential)(?:$|_)"
)


def contains_secret(value: str) -> bool:
    return bool(SECRET_PATTERN.search(value))


def redact_url(url: str) -> str:
    parsed = urlsplit(url)
    query = urlencode(
        [
            (key, "***" if SENSITIVE_QUERY_KEYS.search(key) else value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        ],
        doseq=True,
    )
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, ""))
