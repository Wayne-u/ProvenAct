from __future__ import annotations

import json
import re
from typing import Any
from uuid import uuid4

from ....runtime.internal_protocol import contains_internal_tool_protocol
from .base import ProviderAdapter


_DSML = r"\s*[|｜]\s*[|｜]\s*DSML\s*[|｜]\s*[|｜]\s*"
_TOOL_CALLS = re.compile(
    rf"<{_DSML}tool_calls>\s*(.*?)\s*</{_DSML}tool_calls>",
    re.DOTALL | re.IGNORECASE,
)
_INVOKE = re.compile(
    rf'<{_DSML}invoke\s+name\s*=\s*"([^"]+)"\s*>(.*?)</{_DSML}invoke>',
    re.DOTALL | re.IGNORECASE,
)
_PARAMETER = re.compile(
    rf'<{_DSML}parameter\s+name\s*=\s*"([^"]+)"\s+'
    rf'string\s*=\s*"(true|false)"\s*>(.*?)</{_DSML}parameter>',
    re.DOTALL | re.IGNORECASE,
)


def _only_whitespace_between(value: str, matches: list[re.Match[str]]) -> bool:
    cursor = 0
    for match in matches:
        if value[cursor : match.start()].strip():
            return False
        cursor = match.end()
    return not value[cursor:].strip()


class OpenCodeGoAdapter(ProviderAdapter):
    supports_tool_choice = False

    def normalize_base_url(self, _base_url: str) -> str:
        return "https://opencode.ai/zen/go/v1"

    def default_max_output_tokens(self, model: str) -> int:
        return 64_000 if model.startswith("deepseek-v4") else 16_000

    def thinking_options_for_model(
        self,
        model: str,
        enabled: bool,
        effort: str,
    ) -> dict[str, Any]:
        if not (model.startswith("deepseek-v4") or model.startswith("mimo-v2.5")):
            return {}
        options: dict[str, Any] = {
            "extra_body": {"thinking": {"type": "enabled" if enabled else "disabled"}}
        }
        if enabled:
            if model.startswith("deepseek-v4"):
                options["reasoning_effort"] = "max" if effort == "xhigh" else "high"
            else:
                options["reasoning_effort"] = "high" if effort == "xhigh" else effort
        return options

    def normalize_tool_decision(self, decision: dict[str, Any]) -> dict[str, Any]:
        if decision.get("tool_calls"):
            return decision
        content = decision.get("content") or ""
        blocks = list(_TOOL_CALLS.finditer(content))
        if not blocks:
            return decision
        if len(blocks) != 1:
            raise ValueError("OpenCode Go 返回了多个 DSML 工具调用块")
        block = blocks[0]
        invokes = list(_INVOKE.finditer(block.group(1)))
        if not invokes or not _only_whitespace_between(block.group(1), invokes):
            raise ValueError("OpenCode Go 返回了无效的 DSML 工具调用")
        calls = []
        for invoke in invokes:
            arguments: dict[str, Any] = {}
            parameters = list(_PARAMETER.finditer(invoke.group(2)))
            if not _only_whitespace_between(invoke.group(2), parameters):
                raise ValueError("OpenCode Go 返回了无效的 DSML 工具参数")
            for parameter in parameters:
                name, is_string, raw_value = parameter.groups()
                try:
                    arguments[name] = (
                        raw_value.strip()
                        if is_string.casefold() == "true"
                        else json.loads(raw_value)
                    )
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"OpenCode Go 的 DSML 参数不是有效 JSON：{name}"
                    ) from exc
            calls.append(
                {
                    "id": f"call_dsml_{uuid4().hex}",
                    "type": "function",
                    "function": {
                        "name": invoke.group(1),
                        "arguments": json.dumps(arguments, ensure_ascii=False),
                    },
                }
            )
        outside = f"{content[:block.start()]}{content[block.end():]}".strip()
        if contains_internal_tool_protocol(outside):
            raise ValueError("OpenCode Go 的 DSML 工具调用块之外仍包含内部协议")
        return {**decision, "content": outside, "tool_calls": calls}
