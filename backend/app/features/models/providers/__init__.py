from .base import ProviderAdapter
from .deepseek import DeepSeekAdapter
from .ollama import OllamaAdapter


_GENERIC = ProviderAdapter()
_DEEPSEEK = DeepSeekAdapter()
_OLLAMA = OllamaAdapter()


def provider_adapter(provider: str, base_url: str) -> ProviderAdapter:
    if provider == "deepseek":
        return _DEEPSEEK
    if provider == "ollama" or ":11434" in base_url:
        return _OLLAMA
    return _GENERIC
