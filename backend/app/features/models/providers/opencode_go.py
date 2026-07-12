from __future__ import annotations

from .base import ProviderAdapter


class OpenCodeGoAdapter(ProviderAdapter):
    def normalize_base_url(self, _base_url: str) -> str:
        return "https://opencode.ai/zen/go/v1"
