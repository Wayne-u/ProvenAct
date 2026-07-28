import asyncio

import pytest

from app.features.models.client import ModelClient
from app.persistence.database import init_database
from app.features.rag.runtime import RagRuntime, RagUnavailable


@pytest.mark.asyncio
async def test_rag_runtime_is_disabled_until_explicitly_started():
    runtime = RagRuntime()

    assert runtime.status.enabled is False
    assert runtime.status.state == "disabled"
    runtime.restart_background()
    assert runtime._task is None
    with pytest.raises(RagUnavailable, match="RAG 已禁用"):
        await runtime.wait_ready()


@pytest.mark.asyncio
async def test_rag_runtime_warms_in_background_and_stays_ready(monkeypatch):
    init_database()
    embedding_started = asyncio.Event()
    release_embedding = asyncio.Event()
    warmup_order: list[str] = []

    async def embeddings(_client, _texts, *, unload_local=True):
        assert unload_local is False
        warmup_order.append("embedding")
        embedding_started.set()
        await release_embedding.wait()
        return [[0.0]]

    async def unload(_client):
        return None

    monkeypatch.setattr(ModelClient, "embeddings", embeddings)
    monkeypatch.setattr(ModelClient, "unload", unload)
    monkeypatch.setattr(
        "app.features.rag.runtime.reranker.warmup",
        lambda: warmup_order.append("reranker"),
    )
    monkeypatch.setattr("app.features.rag.runtime.reranker.unload", lambda: None)

    runtime = RagRuntime()
    runtime.start_background()
    await asyncio.wait_for(embedding_started.wait(), timeout=1)

    assert runtime.status.state == "warming_embedding"
    assert runtime.status.embedding_ready is False

    release_embedding.set()
    await runtime.wait_ready()

    assert runtime.status.state == "ready"
    assert runtime.status.embedding_ready is True
    assert runtime.status.reranker_ready is True
    assert warmup_order == ["embedding", "reranker"]
    await runtime.stop()


@pytest.mark.asyncio
async def test_rag_runtime_failure_does_not_raise_from_background_start(monkeypatch):
    init_database()
    unloaded: list[str] = []

    async def fail(_client, _texts, *, unload_local=True):
        del unload_local
        raise RuntimeError("embedding offline")

    async def unload(_client):
        unloaded.append("embedding")

    monkeypatch.setattr(ModelClient, "embeddings", fail)
    monkeypatch.setattr(ModelClient, "unload", unload)
    monkeypatch.setattr("app.features.rag.runtime.reranker.warmup", lambda: None)
    monkeypatch.setattr(
        "app.features.rag.runtime.reranker.unload",
        lambda: unloaded.append("reranker"),
    )
    runtime = RagRuntime()
    runtime.start_background()

    with pytest.raises(RagUnavailable, match="embedding offline"):
        await runtime.wait_ready()
    assert runtime.status.state == "failed"
    assert runtime.status.embedding_ready is False
    assert runtime.status.reranker_ready is False
    assert unloaded == ["embedding", "reranker"]
