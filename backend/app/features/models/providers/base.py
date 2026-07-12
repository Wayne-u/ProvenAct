from __future__ import annotations

from typing import Any


class ProviderAdapter:
    is_local = False
    rejects_tool_choice_with_thinking = False

    def normalize_base_url(self, base_url: str) -> str:
        return base_url.rstrip("/")

    def thinking_options(self, enabled: bool, effort: str) -> dict[str, Any]:
        return {"reasoning_effort": effort} if enabled else {}
