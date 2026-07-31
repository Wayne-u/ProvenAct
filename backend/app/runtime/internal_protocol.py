from __future__ import annotations

import re


_DSML = r"\s*[|｜]\s*[|｜]\s*DSML\s*[|｜]\s*[|｜]\s*"
_DSML_TAG = rf"(?:{_DSML})(?:tool_calls?|invoke|parameter)"
_RAW_TOOL_TAG = r"(?:tool_calls?|invoke)"
_PROTOCOL_TAG = re.compile(
    rf"<\s*/?\s*(?:{_DSML_TAG}|{_RAW_TOOL_TAG})\b|{_DSML_TAG}\b",
    re.IGNORECASE,
)
_PROTOCOL_OPEN = re.compile(
    rf"^\s*<\s*(?:{_DSML_TAG}|{_RAW_TOOL_TAG})\b",
    re.IGNORECASE,
)
_PROTOCOL_CLOSE = re.compile(
    rf"</\s*(?:{_DSML_TAG}|{_RAW_TOOL_TAG})\s*>\s*$",
    re.IGNORECASE,
)
_STREAM_MARKERS = (
    "<||dsml||tool_calls",
    "<||dsml||tool_call",
    "<||dsml||invoke",
    "<tool_calls",
    "<tool_call",
    "<invoke",
)


def contains_internal_tool_protocol(content: str) -> bool:
    return bool(_PROTOCOL_TAG.search(content))


def visible_text_before_internal_protocol(content: str) -> str:
    normalized = content.replace("｜", "|")
    compact = re.sub(r"\s+", "", normalized).casefold()
    positions = [compact.find(marker) for marker in _STREAM_MARKERS]
    found = [position for position in positions if position >= 0]
    if found:
        compact_limit = min(found)
        consumed = 0
        for index, char in enumerate(normalized):
            if not char.isspace():
                if consumed == compact_limit:
                    return content[:index].rstrip()
                consumed += 1
    last_open = normalized.rfind("<")
    if last_open >= 0:
        suffix = re.sub(r"\s+", "", normalized[last_open:]).casefold()
        if any(marker.startswith(suffix) for marker in _STREAM_MARKERS):
            return content[:last_open].rstrip()
    return content


def is_internal_tool_protocol_block(content: str) -> bool:
    return bool(_PROTOCOL_OPEN.search(content) and _PROTOCOL_CLOSE.search(content))
