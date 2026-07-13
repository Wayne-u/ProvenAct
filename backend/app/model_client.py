from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
from openai import AsyncOpenAI

from .models import ModelProfile
from .features.models.providers import provider_adapter
from .security import read_api_key


class ModelClient:
    def __init__(self, profile: ModelProfile):
        self.profile = profile
        self.provider = provider_adapter(profile.provider, profile.base_url)
        self._client_options = {
            "base_url": self.provider.normalize_base_url(profile.base_url) + "/",
            "api_key": read_api_key(profile.api_key_ref),
        }

    def _client(self) -> AsyncOpenAI:
        return AsyncOpenAI(
            **self._client_options,
        )

    async def _prepare_local_generation(self) -> None:
        if not self.provider.is_local:
            return
        from .features.rag.retrieval import reranker

        await asyncio.to_thread(reranker.unload)

    async def embeddings(
        self,
        texts: list[str],
        *,
        unload_local: bool = True,
        local_num_gpu: int | None = None,
    ) -> list[list[float]]:
        if self.provider.is_local and local_num_gpu is not None:
            payload: dict[str, Any] = {
                "model": self.profile.model,
                "input": texts,
                "options": {"num_gpu": local_num_gpu},
            }
            if self.profile.dimensions:
                payload["dimensions"] = self.profile.dimensions
            if unload_local:
                payload["keep_alive"] = 0
            async with httpx.AsyncClient(timeout=600) as client:
                response = await client.post(
                    self.profile.base_url.rstrip("/").removesuffix("/v1") + "/api/embed",
                    json=payload,
                )
                response.raise_for_status()
            return response.json()["embeddings"]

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
                await self.unload()

    async def unload(self) -> None:
        base_url = self.profile.base_url.rstrip("/")
        if not self.provider.is_local:
            return
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(
                base_url.removesuffix("/v1") + "/api/generate",
                json={"model": self.profile.model, "keep_alive": 0, "stream": False},
            )
            response.raise_for_status()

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
    ) -> tuple[str, dict[str, Any]]:
        await self._prepare_local_generation()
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
        try:
            async with self._client() as client:
                response = await client.chat.completions.create(**kwargs)
        finally:
            await self.unload()
        usage = response.usage
        message = response.choices[0].message
        reasoning_content = getattr(message, "reasoning_content", None)
        if not reasoning_content and message.model_extra:
            reasoning_content = message.model_extra.get("reasoning_content")
        content = message.content or ""
        details = getattr(usage, "completion_tokens_details", None) if usage else None
        return content, {
            "input_tokens": int(usage.prompt_tokens or 0) if usage else 0,
            "output_tokens": int(usage.completion_tokens or 0) if usage else 0,
            "total_tokens": int(usage.total_tokens or 0) if usage else 0,
            "finish_reason": response.choices[0].finish_reason or "",
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "reasoning_tokens": int(getattr(details, "reasoning_tokens", 0) or 0),
            "content_chars": len(content),
            "reasoning_chars": len(reasoning_content or ""),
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
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        await self._prepare_local_generation()
        kwargs: dict[str, Any] = {
            "model": self.profile.model,
            "messages": messages,
            "tools": tools,
            "temperature": 0.1,
            "max_tokens": 1600,
        }
        enabled = thinking_effort != "off"
        if self.provider.supports_tool_choice and not (
            enabled and self.provider.rejects_tool_choice_with_thinking
        ):
            kwargs["tool_choice"] = tool_choice
        kwargs.update(
            self.provider.thinking_options_for_model(
                self.profile.model,
                enabled,
                thinking_effort,
            )
        )
        try:
            async with self._client() as client:
                response = await client.chat.completions.create(**kwargs)
        finally:
            await self.unload()
        usage = response.usage
        return response.choices[0].message.model_dump(exclude_none=True), {
            "input_tokens": int(usage.prompt_tokens or 0) if usage else 0,
            "output_tokens": int(usage.completion_tokens or 0) if usage else 0,
            "total_tokens": int(usage.total_tokens or 0) if usage else 0,
            "finish_reason": response.choices[0].finish_reason or "",
        }
