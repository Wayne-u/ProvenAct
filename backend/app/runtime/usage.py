from __future__ import annotations

from typing import Any


def add_model_usage(target: Any, usage: dict[str, Any]) -> None:
    input_tokens = max(0, int(usage.get("input_tokens", 0) or 0))
    cached_tokens = max(0, int(usage.get("cached_input_tokens", 0) or 0))
    target.input_tokens += input_tokens
    target.output_tokens += max(0, int(usage.get("output_tokens", 0) or 0))
    target.reasoning_tokens += max(0, int(usage.get("reasoning_tokens", 0) or 0))
    target.cached_input_tokens += min(input_tokens, cached_tokens)
    target.model_calls += 1
    target.peak_input_tokens = max(target.peak_input_tokens, input_tokens)


def add_usage_totals(target: Any, source: Any) -> None:
    target.input_tokens += source.input_tokens
    target.output_tokens += source.output_tokens
    target.reasoning_tokens += source.reasoning_tokens
    target.cached_input_tokens += source.cached_input_tokens
    target.model_calls += source.model_calls
    target.peak_input_tokens = max(target.peak_input_tokens, source.peak_input_tokens)
