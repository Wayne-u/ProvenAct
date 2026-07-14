import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.features.models.client import ModelClient
from app.persistence.models import ModelProfile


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
    monkeypatch.setattr(ModelClient, "_unload", unload)

    vectors = await ModelClient(profile).embeddings(["测试"])

    assert vectors == [[0.3, 0.4]]
    openai_client.embeddings.create.assert_awaited_once_with(
        model="qwen3-embedding:0.6b-rag",
        input=["测试"],
        dimensions=1024,
    )
    unload.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "base_url", "expected_parallelism"),
    [
        ("ollama", "http://localhost:11434/v1", 1),
        ("deepseek", "https://api.deepseek.com/v1", 3),
    ],
)
async def test_only_local_embedding_requests_share_inference_slot(
    monkeypatch, provider, base_url, expected_parallelism
):
    profile = ModelProfile(
        name="embedding",
        kind="embedding",
        provider=provider,
        base_url=base_url,
        model="qwen3-embedding:0.6b-rag",
        dimensions=1024,
    )
    state = {"active": 0, "max_active": 0}

    async def create(**_kwargs):
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        await asyncio.sleep(0.01)
        state["active"] -= 1
        return SimpleNamespace(data=[SimpleNamespace(index=0, embedding=[0.1])])

    openai_client = AsyncMock()
    openai_client.embeddings.create.side_effect = create
    context = AsyncMock()
    context.__aenter__.return_value = openai_client
    monkeypatch.setattr(ModelClient, "_client", lambda _self: context)

    await asyncio.gather(
        ModelClient(profile).embeddings(["一"], unload_local=False),
        ModelClient(profile).embeddings(["二"], unload_local=False),
        ModelClient(profile).embeddings(["三"], unload_local=False),
    )

    assert state["max_active"] == expected_parallelism


@pytest.mark.asyncio
async def test_tool_decision_does_not_unload_rag_before_local_generation(monkeypatch):
    profile = ModelProfile(
        name="local chat",
        kind="chat",
        provider="ollama",
        base_url="http://localhost:11434/v1",
        model="qwen-test",
    )
    message = SimpleNamespace(
        model_dump=lambda **_kwargs: {"content": "直接回答"},
    )
    response = SimpleNamespace(
        usage=None,
        choices=[SimpleNamespace(message=message, finish_reason="stop")],
    )
    openai_client = AsyncMock()
    openai_client.chat.completions.create.return_value = response
    context = AsyncMock()
    context.__aenter__.return_value = openai_client
    unload = AsyncMock()
    monkeypatch.setattr(ModelClient, "_client", lambda _self: context)
    monkeypatch.setattr(ModelClient, "_unload", unload)

    decision, _usage = await ModelClient(profile).tool_decision_with_usage(
        [{"role": "user", "content": "你好"}],
        [],
        thinking_effort="off",
    )

    assert decision["content"] == "直接回答"
    call = openai_client.chat.completions.create.await_args.kwargs
    assert "tools" not in call
    assert "tool_choice" not in call
    unload.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_provider_without_native_required_omits_tool_choice(monkeypatch):
    profile = ModelProfile(
        name="OpenCode Go",
        kind="chat",
        provider="opencode_go",
        base_url="https://opencode.ai/zen/go/v1",
        model="glm-test",
    )
    message = SimpleNamespace(model_dump=lambda **_kwargs: {"content": "直接回答"})
    response = SimpleNamespace(
        usage=None,
        choices=[SimpleNamespace(message=message, finish_reason="stop")],
    )
    openai_client = AsyncMock()
    openai_client.chat.completions.create.return_value = response
    context = AsyncMock()
    context.__aenter__.return_value = openai_client
    monkeypatch.setattr(ModelClient, "_client", lambda _self: context)

    await ModelClient(profile).tool_decision_with_usage(
        [{"role": "user", "content": "查资料"}],
        [{"type": "function", "function": {"name": "search"}}],
        thinking_effort="off",
        tool_choice="required",
    )

    call = openai_client.chat.completions.create.await_args.kwargs
    assert call["tools"]
    assert "tool_choice" not in call
