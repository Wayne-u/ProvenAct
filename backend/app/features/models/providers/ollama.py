from __future__ import annotations

from typing import Any

from .base import ProviderAdapter


class OllamaAdapter(ProviderAdapter):
    is_local = True

    def thinking_options(self, enabled: bool, effort: str) -> dict[str, Any]:
        return {
            "reasoning_effort": (
                "high" if enabled and effort == "xhigh" else effort if enabled else "none"
            )
        }
