from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from openai import AsyncOpenAI

from ...persistence.models import ModelProfile
from ...runtime.inference import local_inference_slot
from ...runtime.local_model_lease import register_local_model, release_local_model
from .credentials import read_api_key
from .providers import provider_adapter
from .streaming import collect_chat_completion


MODEL_MAX_RECONNECTS = 5
MODEL_INCOMPLETE_STREAM_RECONNECTS = 1


class IncompleteModelStreamError(RuntimeError):
    pass


def _usage_member(source: Any, name: str) -> Any:
    if source is None:
        return None
    value = source.get(name) if isinstance(source, dict) else getattr(source, name, None)
    if value is None and not isinstance(source, dict):
        value = (getattr(source, "model_extra", None) or {}).get(name)
    return value


def _usage_value(source: Any, name: str) -> int:
    value = _usage_member(source, name)
    return max(0, int(value or 0))


def normalize_model_usage(usage: Any) -> dict[str, int]:
    prompt_tokens = _usage_value(usage, "prompt_tokens")
    raw_input_tokens = _usage_value(usage, "input_tokens")
    prompt_cache_hit = _usage_value(usage, "prompt_cache_hit_tokens")
    prompt_cache_miss = _usage_value(usage, "prompt_cache_miss_tokens")
    cache_read = _usage_value(usage, "cache_read_input_tokens")
    cache_creation = _usage_value(usage, "cache_creation_input_tokens")
    input_tokens = max(
        prompt_tokens,
        raw_input_tokens + cache_read + cache_creation,
        prompt_cache_hit + prompt_cache_miss,
    )
    completion_tokens = max(
        _usage_value(usage, "completion_tokens"),
        _usage_value(usage, "output_tokens"),
    )
    prompt_details = _usage_member(usage, "prompt_tokens_details")
    input_details = _usage_member(usage, "input_tokens_details")
    completion_details = _usage_member(usage, "completion_tokens_details")
    cached_tokens = max(
        _usage_value(prompt_details, "cached_tokens"),
        _usage_value(input_details, "cached_tokens"),
        prompt_cache_hit,
        cache_read,
    )
    return {
        "input_tokens": input_tokens,
        "output_tokens": completion_tokens,
        "total_tokens": max(
            _usage_value(usage, "total_tokens"),
            input_tokens + completion_tokens,
        ),
        "reasoning_tokens": max(
            _usage_value(completion_details, "reasoning_tokens"),
            _usage_value(usage, "reasoning_tokens"),
        ),
        "cached_input_tokens": min(input_tokens, cached_tokens),
    }


def _has_actionable_stream_payload(streamed) -> bool:
    message = streamed.message
    return bool(
        str(message.get("content") or "").strip()
        or message.get("tool_calls")
        or streamed.reasoning_content
        or streamed.finish_reason
        or streamed.usage is not None
    )


def _incomplete_stream_detail(streamed) -> str:
    message = streamed.message
    return (
        f"reasoning_chars={len(message.get('reasoning_content') or '')}, "
        f"finish_reason={streamed.finish_reason or 'missing'}, "
        f"usage={'present' if streamed.usage is not None else 'missing'}"
    )


class ModelClient:
    def __init__(self, profile: ModelProfile):
        self.profile = profile
        self.provider = provider_adapter(profile.provider)
        self._client_options = {
            "base_url": self.provider.normalize_base_url(profile.base_url) + "/",
            "api_key": read_api_key(profile.api_key_ref),
            "max_retries": MODEL_MAX_RECONNECTS,
        }

    def _client(self) -> AsyncOpenAI:
        return AsyncOpenAI(
            **self._client_options,
        )

    async def _stream_with_reconnects(
        self,
        kwargs: dict[str, Any],
        on_text_snapshot: Callable[[str], Awaitable[None]],
    ):
        incomplete_stream_reconnects = 0
        transport_stream_reconnects = 0
        while True:
            visible_text_sent = False

            async def observe(text: str) -> None:
                nonlocal visible_text_sent
                visible_text_sent = visible_text_sent or bool(text)
                await on_text_snapshot(text)

            try:
                async with self._client() as client:
                    stream = await client.chat.completions.create(
                        **kwargs,
                        stream=True,
                        stream_options={"include_usage": True},
                    )
                    streamed = await collect_chat_completion(
                        stream,
                        visible_text=self.provider.visible_stream_text,
                        on_text_snapshot=observe,
                    )
            except httpx.RemoteProtocolError:
                if visible_text_sent or transport_stream_reconnects == MODEL_MAX_RECONNECTS:
                    raise
                transport_stream_reconnects += 1
                continue
            if _has_actionable_stream_payload(streamed):
                return (
                    streamed,
                    incomplete_stream_reconnects,
                    transport_stream_reconnects,
                )
            if incomplete_stream_reconnects == MODEL_INCOMPLETE_STREAM_RECONNECTS:
                raise IncompleteModelStreamError(
                    "模型连续返回不完整响应：没有正文或工具调用；"
                    + _incomplete_stream_detail(streamed)
                )
            incomplete_stream_reconnects += 1

    async def embeddings(
        self,
        texts: list[str],
        *,
        unload_local: bool = True,
    ) -> list[list[float]]:
        async with local_inference_slot(self.provider.is_local):
            if self.provider.is_local and not unload_local:
                register_local_model(self.profile.base_url, self.profile.model)
            kwargs = {"model": self.profile.model, "input": texts}
            if self.profile.dimensions:
                kwargs["dimensions"] = self.profile.dimensions
            try:
                async with self._client() as client:
                    response = await client.embeddings.create(**kwargs)
                return [
                    item.embedding for item in sorted(response.data, key=lambda item: item.index)
                ]
            finally:
                if unload_local:
                    await self._unload()

    async def _unload(self) -> None:
        base_url = self.profile.base_url.rstrip("/")
        if not self.provider.is_local:
            return
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(
                base_url.removesuffix("/v1") + "/api/generate",
                json={"model": self.profile.model, "keep_alive": 0, "stream": False},
            )
            response.raise_for_status()
        release_local_model(self.profile.base_url, self.profile.model)

    async def unload(self) -> None:
        async with local_inference_slot(self.provider.is_local):
            await self._unload()

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1200,
        thinking_enabled: bool = False,
        thinking_effort: str = "medium",
        response_format: dict[str, Any] | None = None,
    ) -> str:
        content, _usage = await self.complete_with_usage(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            thinking_enabled=thinking_enabled,
            thinking_effort=thinking_effort,
            response_format=response_format,
        )
        return content

    async def complete_with_usage(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1200,
        thinking_enabled: bool = False,
        thinking_effort: str = "medium",
        response_format: dict[str, Any] | None = None,
        on_text_snapshot: Callable[[str], Awaitable[None]] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        kwargs = {
            "model": self.profile.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format:
            kwargs["response_format"] = response_format
        kwargs.update(
            self.provider.thinking_options_for_model(
                self.profile.model,
                thinking_enabled,
                thinking_effort,
            )
        )
        started = time.perf_counter()
        async with local_inference_slot(self.provider.is_local):
            try:
                if on_text_snapshot:
                    (
                        streamed,
                        incomplete_stream_reconnects,
                        transport_stream_reconnects,
                    ) = await self._stream_with_reconnects(kwargs, on_text_snapshot)
                else:
                    async with self._client() as client:
                        response = await client.chat.completions.create(**kwargs)
            finally:
                await self._unload()
        if on_text_snapshot:
            usage = streamed.usage
            content = streamed.message.get("content") or ""
            reasoning_content = streamed.reasoning_content
            finish_reason = streamed.finish_reason
        else:
            incomplete_stream_reconnects = 0
            transport_stream_reconnects = 0
            usage = response.usage
            message = response.choices[0].message
            reasoning_content = getattr(message, "reasoning_content", None)
            if not reasoning_content and message.model_extra:
                reasoning_content = message.model_extra.get("reasoning_content")
            content = message.content or ""
            finish_reason = response.choices[0].finish_reason or ""
        return content, {
            **normalize_model_usage(usage),
            "finish_reason": finish_reason,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "content_chars": len(content),
            "reasoning_chars": len(reasoning_content or ""),
            "incomplete_stream_reconnects": incomplete_stream_reconnects,
            "transport_stream_reconnects": transport_stream_reconnects,
        }

    async def tool_decision(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        thinking_effort: str = "medium",
        tool_choice: str = "auto",
    ) -> dict[str, Any]:
        decision, _usage = await self.tool_decision_with_usage(
            messages,
            tools,
            thinking_effort=thinking_effort,
            tool_choice=tool_choice,
        )
        return decision

    async def tool_decision_with_usage(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        thinking_effort: str = "medium",
        tool_choice: str = "auto",
        max_tokens: int = 1600,
        on_text_snapshot: Callable[[str], Awaitable[None]] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        enabled = thinking_effort != "off"
        kwargs: dict[str, Any] = {
            "model": self.profile.model,
            "messages": self.provider.prepare_messages_for_model(
                messages,
                self.profile.model,
                enabled,
            ),
            "temperature": 0.1,
            "max_tokens": max_tokens,
        }
        if tools:
            kwargs["tools"] = tools
        if (
            tools
            and self.provider.supports_tool_choice
            and not (enabled and self.provider.rejects_tool_choice_with_thinking)
        ):
            kwargs["tool_choice"] = tool_choice
        kwargs.update(
            self.provider.thinking_options_for_model(
                self.profile.model,
                enabled,
                thinking_effort,
            )
        )
        started = time.perf_counter()
        async with local_inference_slot(self.provider.is_local):
            try:
                if on_text_snapshot:
                    (
                        streamed,
                        incomplete_stream_reconnects,
                        transport_stream_reconnects,
                    ) = await self._stream_with_reconnects(kwargs, on_text_snapshot)
                else:
                    async with self._client() as client:
                        response = await client.chat.completions.create(**kwargs)
            finally:
                await self._unload()
        if on_text_snapshot:
            usage = streamed.usage
            finish_reason = streamed.finish_reason
            raw_decision = streamed.message
        else:
            incomplete_stream_reconnects = 0
            transport_stream_reconnects = 0
            usage = response.usage
            finish_reason = response.choices[0].finish_reason or ""
            raw_decision = response.choices[0].message.model_dump(exclude_none=True)
        decision = self.provider.normalize_tool_decision(raw_decision)
        return decision, {
            **normalize_model_usage(usage),
            "finish_reason": finish_reason,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "incomplete_stream_reconnects": incomplete_stream_reconnects,
            "transport_stream_reconnects": transport_stream_reconnects,
        }
