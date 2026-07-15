from __future__ import annotations

import re


_DSML = r"\s*[|｜]\s*[|｜]\s*DSML\s*[|｜]\s*[|｜]\s*"
_PROTOCOL_TAG = re.compile(
    rf"<\s*/?\s*(?:{_DSML})?(?:tool_calls|invoke)\b",
    re.IGNORECASE,
)
_PROTOCOL_OPEN = re.compile(
    rf"^\s*<\s*(?:{_DSML})?(?:tool_calls|invoke)\b",
    re.IGNORECASE,
)
_PROTOCOL_CLOSE = re.compile(
    rf"</\s*(?:{_DSML})?(?:tool_calls|invoke)\s*>\s*$",
    re.IGNORECASE,
)


def contains_internal_tool_protocol(content: str) -> bool:
    return bool(_PROTOCOL_TAG.search(content))


def is_internal_tool_protocol_block(content: str) -> bool:
    return bool(_PROTOCOL_OPEN.search(content) and _PROTOCOL_CLOSE.search(content))
