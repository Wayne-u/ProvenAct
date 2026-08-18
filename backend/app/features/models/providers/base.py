from __future__ import annotations

from typing import Any

from app.runtime.internal_protocol import visible_text_before_internal_protocol


def require_tool_reasoning_content(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    return [
        {**message, "reasoning_content": message.get("reasoning_content") or ""}
        if message.get("role") == "assistant" and message.get("tool_calls")
        else message
        for message in messages
    ]


class ProviderAdapter:
    is_local = False
    rejects_tool_choice_with_thinking = False
    supports_tool_choice = True

    def normalize_base_url(self, base_url: str) -> str:
        return base_url.rstrip("/")

    def thinking_options(self, enabled: bool, effort: str) -> dict[str, Any]:
        return {"reasoning_effort": effort} if enabled else {}

    def thinking_options_for_model(
        self,
        model: str,
        enabled: bool,
        effort: str,
    ) -> dict[str, Any]:
        return self.thinking_options(enabled, effort)

    def normalize_tool_decision(self, decision: dict[str, Any]) -> dict[str, Any]:
        return decision

    def prepare_messages_for_model(
        self,
        messages: list[dict[str, Any]],
        model: str,
        thinking_enabled: bool,
    ) -> list[dict[str, Any]]:
        return messages

    def visible_stream_text(self, content: str) -> str:
        return visible_text_before_internal_protocol(content)
