from .base import ProviderAdapter
from .deepseek import DeepSeekAdapter
from .ollama import OllamaAdapter
from .opencode_go import OpenCodeGoAdapter


_GENERIC = ProviderAdapter()
_DEEPSEEK = DeepSeekAdapter()
_OLLAMA = OllamaAdapter()
_OPENCODE_GO = OpenCodeGoAdapter()
_ADAPTERS = {
    "deepseek": _DEEPSEEK,
    "ollama": _OLLAMA,
    "opencode_go": _OPENCODE_GO,
    "openai": _GENERIC,
    "openai_compatible": _GENERIC,
    "siliconflow": _GENERIC,
}


def provider_adapter(provider: str) -> ProviderAdapter:
    try:
        return _ADAPTERS[provider]
    except KeyError as exc:
        raise ValueError(f"不支持的模型供应商：{provider}") from exc
