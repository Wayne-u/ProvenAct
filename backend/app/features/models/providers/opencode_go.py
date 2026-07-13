from __future__ import annotations

from typing import Any

from .base import ProviderAdapter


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
