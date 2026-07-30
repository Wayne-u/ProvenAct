from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def resolve_thinking(profile: dict, effort: str) -> dict:
    backend = str(ROOT / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    from app.features.models.providers import provider_adapter

    adapter = provider_adapter(profile["provider"], profile["base_url"])
    options = adapter.thinking_options_for_model(
        profile["model"],
        effort != "off",
        "medium" if effort == "off" else effort,
    )
    if effort != "off" and not options:
        raise RuntimeError(
            f"{profile['provider']}/{profile['model']} 没有声明思考模式参数，"
            f"不能运行 thinking_effort={effort}"
        )
    effective = options.get("reasoning_effort", "off" if effort == "off" else "provider")
    return {
        "requested": effort,
        "effective_reasoning_effort": effective,
        "provider_options": options,
    }
