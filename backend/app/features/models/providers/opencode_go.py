from __future__ import annotations

import json
import re
from typing import Any
from uuid import uuid4

from .base import ProviderAdapter


_DSML = r"\s*[|｜]\s*[|｜]\s*DSML\s*[|｜]\s*[|｜]\s*"
_TOOL_CALLS = re.compile(rf"<{_DSML}tool_calls>\s*(.*?)\s*</{_DSML}tool_calls>", re.DOTALL)
_INVOKE = re.compile(rf'<{_DSML}invoke\s+name="([^"]+)">(.*?)</{_DSML}invoke>', re.DOTALL)
_PARAMETER = re.compile(
    rf'<{_DSML}parameter\s+name="([^"]+)"\s+string="(true|false)">(.*?)</{_DSML}parameter>',
    re.DOTALL,
)


class OpenCodeGoAdapter(ProviderAdapter):
    supports_tool_choice = False

    def normalize_base_url(self, _base_url: str) -> str:
        return "https://opencode.ai/zen/go/v1"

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
        block = _TOOL_CALLS.fullmatch(content.strip())
        if not block:
            return decision
        calls = []
        for invoke in _INVOKE.finditer(block.group(1)):
            arguments: dict[str, Any] = {}
            for parameter in _PARAMETER.finditer(invoke.group(2)):
                name, is_string, raw_value = parameter.groups()
                arguments[name] = (
                    raw_value.strip() if is_string == "true" else json.loads(raw_value)
                )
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
        if not calls:
            raise ValueError("OpenCode Go 返回了无效的 DSML 工具调用")
        return {**decision, "content": "", "tool_calls": calls}
