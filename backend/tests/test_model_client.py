from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.model_client import ModelClient
from app.models import ModelProfile


@pytest.mark.asyncio
async def test_local_embeddings_use_cpu_native_ollama_request(monkeypatch):
    profile = ModelProfile(
        name="本地 embedding",
        kind="embedding",
        provider="ollama",
        base_url="http://localhost:11434/v1",
        model="qwen3-embedding:0.6b-rag",
        dimensions=1024,
    )
    response = Mock()
    response.json.return_value = {"embeddings": [[0.1, 0.2]]}
    client = AsyncMock()
    client.post.return_value = response
    context = AsyncMock()
    context.__aenter__.return_value = client
    monkeypatch.setattr("app.model_client.httpx.AsyncClient", lambda **_kwargs: context)

    vectors = await ModelClient(profile).embeddings(["测试"], local_num_gpu=0)

    assert vectors == [[0.1, 0.2]]
    client.post.assert_awaited_once_with(
        "http://localhost:11434/api/embed",
        json={
            "model": "qwen3-embedding:0.6b-rag",
            "input": ["测试"],
            "options": {"num_gpu": 0},
            "dimensions": 1024,
            "keep_alive": 0,
        },
    )
    response.raise_for_status.assert_called_once_with()


@pytest.mark.asyncio
async def test_default_local_embeddings_keep_openai_compatible_gpu_path(monkeypatch):
    profile = ModelProfile(
        name="普通聊天 embedding",
        kind="embedding",
        provider="ollama",
        base_url="http://localhost:11434/v1",
        model="qwen3-embedding:0.6b-rag",
        dimensions=1024,
    )
    openai_client = AsyncMock()
    openai_client.embeddings.create.return_value = SimpleNamespace(
        data=[SimpleNamespace(index=0, embedding=[0.3, 0.4])]
    )
    context = AsyncMock()
    context.__aenter__.return_value = openai_client
    unload = AsyncMock()
    monkeypatch.setattr(ModelClient, "_client", lambda _self: context)
    monkeypatch.setattr(ModelClient, "unload", unload)

    vectors = await ModelClient(profile).embeddings(["测试"])

    assert vectors == [[0.3, 0.4]]
    openai_client.embeddings.create.assert_awaited_once_with(
        model="qwen3-embedding:0.6b-rag",
        input=["测试"],
        dimensions=1024,
    )
    unload.assert_awaited_once_with()
