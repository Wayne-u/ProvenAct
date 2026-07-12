from .base import ProviderAdapter
from .deepseek import DeepSeekAdapter
from .ollama import OllamaAdapter
from .opencode_go import OpenCodeGoAdapter


_GENERIC = ProviderAdapter()
_DEEPSEEK = DeepSeekAdapter()
_OLLAMA = OllamaAdapter()
_OPENCODE_GO = OpenCodeGoAdapter()


def provider_adapter(provider: str, base_url: str) -> ProviderAdapter:
    if provider == "deepseek":
        return _DEEPSEEK
    if provider == "opencode_go":
        return _OPENCODE_GO
    if provider == "ollama" or ":11434" in base_url:
        return _OLLAMA
    return _GENERIC
