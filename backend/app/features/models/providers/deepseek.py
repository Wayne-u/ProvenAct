from __future__ import annotations

from typing import Any

from .base import ProviderAdapter


class DeepSeekAdapter(ProviderAdapter):
    rejects_tool_choice_with_thinking = True

    def normalize_base_url(self, _base_url: str) -> str:
        return "https://api.deepseek.com"

    def default_max_output_tokens(self, model: str) -> int:
        return 64_000 if model.startswith("deepseek-v4") else 16_000

    def thinking_options(self, enabled: bool, effort: str) -> dict[str, Any]:
        options: dict[str, Any] = {
            "extra_body": {"thinking": {"type": "enabled" if enabled else "disabled"}}
        }
        if enabled:
            options["reasoning_effort"] = "max" if effort == "xhigh" else "high"
        return options
