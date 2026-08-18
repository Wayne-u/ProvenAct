from __future__ import annotations

from typing import Any

from .base import ProviderAdapter, require_tool_reasoning_content


class DeepSeekAdapter(ProviderAdapter):
    rejects_tool_choice_with_thinking = True

    def normalize_base_url(self, _base_url: str) -> str:
        return "https://api.deepseek.com"

    def thinking_options(self, enabled: bool, effort: str) -> dict[str, Any]:
        options: dict[str, Any] = {
            "extra_body": {"thinking": {"type": "enabled" if enabled else "disabled"}}
        }
        if enabled:
            options["reasoning_effort"] = "max" if effort in {"xhigh", "max"} else "high"
        return options

    def prepare_messages_for_model(
        self,
        messages: list[dict[str, Any]],
        model: str,
        thinking_enabled: bool,
    ) -> list[dict[str, Any]]:
        return require_tool_reasoning_content(messages) if thinking_enabled else messages
