import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app.features.models.client import (
    IncompleteModelStreamError,
    MODEL_INCOMPLETE_STREAM_RECONNECTS,
    MODEL_MAX_RECONNECTS,
    ModelClient,
    normalize_model_usage,
)
from app.persistence.models import ModelProfile


class EmptyAsyncStream:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


def test_model_usage_normalizes_cache_details_and_provider_aliases():
    openai_usage = SimpleNamespace(
        prompt_tokens=100,
        completion_tokens=20,
        total_tokens=120,
        prompt_tokens_details=SimpleNamespace(cached_tokens=60),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=5),
    )
    alias_usage = {
        "input_tokens": 80,
        "output_tokens": 10,
        "prompt_cache_hit_tokens": 50,
        "prompt_cache_miss_tokens": 30,
    }
    anthropic_usage = {
        "input_tokens": 20,
        "output_tokens": 5,
        "cache_read_input_tokens": 40,
        "cache_creation_input_tokens": 10,
    }

    assert normalize_model_usage(openai_usage) == {
        "input_tokens": 100,
        "output_tokens": 20,
        "total_tokens": 120,
        "reasoning_tokens": 5,
        "cached_input_tokens": 60,
    }
    assert normalize_model_usage(alias_usage) == {
        "input_tokens": 80,
        "output_tokens": 10,
        "total_tokens": 90,
        "reasoning_tokens": 0,
        "cached_input_tokens": 50,
    }
    assert normalize_model_usage(anthropic_usage) == {
        "input_tokens": 70,
        "output_tokens": 5,
        "total_tokens": 75,
        "reasoning_tokens": 0,
        "cached_input_tokens": 40,
    }


def test_model_client_enables_five_transient_reconnects(monkeypatch):
    profile = ModelProfile(
        name="远程聊天",
        kind="chat",
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-chat",
    )
    captured = {}

    def client_factory(**options):
        captured.update(options)
        return object()

    monkeypatch.setattr("app.features.models.client.AsyncOpenAI", client_factory)

    ModelClient(profile)._client()

    assert MODEL_MAX_RECONNECTS == 5
    assert captured["max_retries"] == 5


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
    leases = []
    monkeypatch.setattr(
        "app.features.models.client.register_local_model",
        lambda lease_base_url, model: leases.append((lease_base_url, model)),
    )

    await asyncio.gather(
        ModelClient(profile).embeddings(["一"], unload_local=False),
        ModelClient(profile).embeddings(["二"], unload_local=False),
        ModelClient(profile).embeddings(["三"], unload_local=False),
    )

    assert state["max_active"] == expected_parallelism
    assert len(leases) == (3 if provider == "ollama" else 0)


@pytest.mark.asyncio
async def test_successful_local_unload_releases_the_model_lease(monkeypatch):
    profile = ModelProfile(
        name="embedding",
        kind="embedding",
        provider="ollama",
        base_url="http://localhost:11434/v1",
        model="embedding-model",
        dimensions=1024,
    )
    response = Mock()
    client = AsyncMock()
    client.post.return_value = response
    context = AsyncMock()
    context.__aenter__.return_value = client
    released = []
    monkeypatch.setattr("app.features.models.client.httpx.AsyncClient", lambda **_kwargs: context)
    monkeypatch.setattr(
        "app.features.models.client.release_local_model",
        lambda base_url, model: released.append((base_url, model)),
    )

    await ModelClient(profile).unload()

    response.raise_for_status.assert_called_once_with()
    assert released == [("http://localhost:11434/v1", "embedding-model")]


@pytest.mark.asyncio
async def test_failed_local_unload_keeps_the_model_lease(monkeypatch):
    profile = ModelProfile(
        name="embedding",
        kind="embedding",
        provider="ollama",
        base_url="http://localhost:11434/v1",
        model="embedding-model",
        dimensions=1024,
    )
    response = Mock()
    response.raise_for_status.side_effect = RuntimeError("unload failed")
    client = AsyncMock()
    client.post.return_value = response
    context = AsyncMock()
    context.__aenter__.return_value = client
    release = Mock()
    monkeypatch.setattr("app.features.models.client.httpx.AsyncClient", lambda **_kwargs: context)
    monkeypatch.setattr("app.features.models.client.release_local_model", release)

    with pytest.raises(RuntimeError, match="unload failed"):
        await ModelClient(profile).unload()

    release.assert_not_called()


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
async def test_tool_decision_stream_accumulates_text_tools_and_usage(monkeypatch):
    profile = ModelProfile(
        name="streaming chat",
        kind="chat",
        provider="openai",
        base_url="https://api.example.com/v1",
        model="stream-model",
    )

    async def chunks():
        yield SimpleNamespace(
            usage=None,
            choices=[
                SimpleNamespace(
                    finish_reason=None,
                    delta=SimpleNamespace(
                        content="你",
                        reasoning_content="想",
                        tool_calls=[
                            SimpleNamespace(
                                index=0,
                                id="call-1",
                                type="function",
                                function=SimpleNamespace(name="read_file", arguments='{"pa'),
                            )
                        ],
                    ),
                )
            ],
        )
        yield SimpleNamespace(
            usage=None,
            choices=[
                SimpleNamespace(
                    finish_reason="tool_calls",
                    delta=SimpleNamespace(
                        content="好",
                        reasoning_content="好了",
                        tool_calls=[
                            SimpleNamespace(
                                index=0,
                                id=None,
                                type=None,
                                function=SimpleNamespace(name=None, arguments='th":"a.py"}'),
                            )
                        ],
                    ),
                )
            ],
        )
        yield SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=7, completion_tokens=3, total_tokens=10),
            choices=[],
        )

    openai_client = AsyncMock()
    openai_client.chat.completions.create.return_value = chunks()
    context = AsyncMock()
    context.__aenter__.return_value = openai_client
    unload = AsyncMock()
    monkeypatch.setattr(ModelClient, "_client", lambda _self: context)
    monkeypatch.setattr(ModelClient, "_unload", unload)
    snapshots = []

    async def observe(text: str):
        snapshots.append(text)

    decision, usage = await ModelClient(profile).tool_decision_with_usage(
        [{"role": "user", "content": "你好"}],
        [{"type": "function", "function": {"name": "read_file"}}],
        thinking_effort="off",
        on_text_snapshot=observe,
    )

    assert snapshots == ["你", "你好"]
    assert decision["content"] == "你好"
    assert decision["reasoning_content"] == "想好了"
    assert decision["tool_calls"] == [
        {
            "id": "call-1",
            "type": "function",
            "function": {"name": "read_file", "arguments": '{"path":"a.py"}'},
        }
    ]
    assert usage["input_tokens"] == 7
    assert usage["output_tokens"] == 3
    assert usage["finish_reason"] == "tool_calls"
    call = openai_client.chat.completions.create.await_args.kwargs
    assert call["stream"] is True
    assert call["stream_options"] == {"include_usage": True}
    unload.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_tool_decision_accepts_a_reasoning_only_completed_stream(monkeypatch):
    profile = ModelProfile(
        name="streaming chat",
        kind="chat",
        provider="openai",
        base_url="https://api.example.com/v1",
        model="stream-model",
    )

    async def incomplete_chunks():
        yield SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=5, completion_tokens=3),
            choices=[
                SimpleNamespace(
                    finish_reason="length",
                    delta=SimpleNamespace(
                        content="",
                        reasoning_content="只有隐藏推理",
                        tool_calls=[],
                    ),
                )
            ],
        )

    openai_client = AsyncMock()
    openai_client.chat.completions.create.return_value = incomplete_chunks()
    context = AsyncMock()
    context.__aenter__.return_value = openai_client
    monkeypatch.setattr(ModelClient, "_client", lambda _self: context)

    decision, usage = await ModelClient(profile).tool_decision_with_usage(
        [{"role": "user", "content": "执行"}],
        [],
        thinking_effort="off",
        on_text_snapshot=AsyncMock(),
    )

    assert decision["content"] == ""
    assert decision["reasoning_content"] == "只有隐藏推理"
    assert usage["finish_reason"] == "length"
    assert usage["incomplete_stream_reconnects"] == 0
    assert openai_client.chat.completions.create.await_count == 1


@pytest.mark.asyncio
async def test_tool_decision_stops_after_one_incomplete_stream_reconnect(monkeypatch):
    profile = ModelProfile(
        name="streaming chat",
        kind="chat",
        provider="openai",
        base_url="https://api.example.com/v1",
        model="stream-model",
    )

    openai_client = AsyncMock()
    openai_client.chat.completions.create.side_effect = [
        EmptyAsyncStream() for _ in range(MODEL_INCOMPLETE_STREAM_RECONNECTS + 1)
    ]
    context = AsyncMock()
    context.__aenter__.return_value = openai_client
    monkeypatch.setattr(ModelClient, "_client", lambda _self: context)

    with pytest.raises(IncompleteModelStreamError, match="没有正文或工具调用"):
        await ModelClient(profile).tool_decision_with_usage(
            [{"role": "user", "content": "执行"}],
            [],
            thinking_effort="off",
            on_text_snapshot=AsyncMock(),
        )

    assert openai_client.chat.completions.create.await_count == 2


@pytest.mark.asyncio
async def test_tool_decision_reconnects_interrupted_body_before_visible_text(monkeypatch):
    profile = ModelProfile(
        name="streaming chat",
        kind="chat",
        provider="openai",
        base_url="https://api.example.com/v1",
        model="stream-model",
    )

    async def interrupted_chunks():
        if False:
            yield None
        raise httpx.RemoteProtocolError(
            "peer closed connection without sending complete message body"
        )

    async def answer_chunks():
        yield SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2),
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    delta=SimpleNamespace(
                        content="完成",
                        reasoning_content=None,
                        tool_calls=[],
                    ),
                )
            ],
        )

    openai_client = AsyncMock()
    openai_client.chat.completions.create.side_effect = [
        interrupted_chunks(),
        answer_chunks(),
    ]
    context = AsyncMock()
    context.__aenter__.return_value = openai_client
    monkeypatch.setattr(ModelClient, "_client", lambda _self: context)

    decision, usage = await ModelClient(profile).tool_decision_with_usage(
        [{"role": "user", "content": "执行"}],
        [],
        thinking_effort="off",
        on_text_snapshot=AsyncMock(),
    )

    assert decision["content"] == "完成"
    assert usage["incomplete_stream_reconnects"] == 0
    assert usage["transport_stream_reconnects"] == 1
    assert openai_client.chat.completions.create.await_count == 2


@pytest.mark.asyncio
async def test_tool_decision_does_not_reconnect_after_visible_text(monkeypatch):
    profile = ModelProfile(
        name="streaming chat",
        kind="chat",
        provider="openai",
        base_url="https://api.example.com/v1",
        model="stream-model",
    )

    async def interrupted_chunks():
        yield SimpleNamespace(
            usage=None,
            choices=[
                SimpleNamespace(
                    finish_reason=None,
                    delta=SimpleNamespace(
                        content="已开始",
                        reasoning_content=None,
                        tool_calls=[],
                    ),
                )
            ],
        )
        raise httpx.RemoteProtocolError(
            "peer closed connection without sending complete message body"
        )

    openai_client = AsyncMock()
    openai_client.chat.completions.create.return_value = interrupted_chunks()
    context = AsyncMock()
    context.__aenter__.return_value = openai_client
    monkeypatch.setattr(ModelClient, "_client", lambda _self: context)

    with pytest.raises(httpx.RemoteProtocolError):
        await ModelClient(profile).tool_decision_with_usage(
            [{"role": "user", "content": "执行"}],
            [],
            thinking_effort="off",
            on_text_snapshot=AsyncMock(),
        )

    assert openai_client.chat.completions.create.await_count == 1


@pytest.mark.asyncio
async def test_opencode_go_sends_required_tool_choice_when_thinking_is_off(monkeypatch):
    profile = ModelProfile(
        name="OpenCode Go",
        kind="chat",
        provider="opencode_go",
        base_url="https://opencode.ai/zen/go/v1",
        model="deepseek-v4-flash",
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
    assert call["tool_choice"] == "required"

    await ModelClient(profile).tool_decision_with_usage(
        [
            {"role": "user", "content": "查资料"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call-search",
                        "type": "function",
                        "function": {"name": "search", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call-search", "content": "结果"},
        ],
        [{"type": "function", "function": {"name": "search"}}],
        thinking_effort="medium",
        tool_choice="required",
    )

    thinking_call = openai_client.chat.completions.create.await_args.kwargs
    assert "tool_choice" not in thinking_call
    assert thinking_call["extra_body"]["thinking"]["type"] == "enabled"
    assert thinking_call["messages"][1]["reasoning_content"] == ""
