from __future__ import annotations

from collections.abc import AsyncIterator

from openai import AsyncOpenAI

from .models import ModelProfile
from .security import read_api_key


class ModelClient:
    def __init__(self, profile: ModelProfile):
        self.profile = profile
        self.client = AsyncOpenAI(
            base_url=profile.base_url.rstrip("/") + "/",
            api_key=read_api_key(profile.api_key_ref),
        )

    async def embeddings(self, texts: list[str]) -> list[list[float]]:
        kwargs = {"model": self.profile.model, "input": texts}
        if self.profile.dimensions:
            kwargs["dimensions"] = self.profile.dimensions
        response = await self.client.embeddings.create(**kwargs)
        return [item.embedding for item in sorted(response.data, key=lambda item: item.index)]

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1200,
    ) -> str:
        response = await self.client.chat.completions.create(
            model=self.profile.model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return response.choices[0].message.content or ""

    async def stream(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1600,
    ) -> AsyncIterator[str]:
        response = await self.client.chat.completions.create(
            model=self.profile.model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
        )
        async for event in response:
            content = event.choices[0].delta.content if event.choices else None
            if content:
                yield content

