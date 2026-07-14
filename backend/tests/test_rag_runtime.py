import asyncio

import pytest

from app.core.config import get_settings
from app.features.models.client import ModelClient
from app.persistence.database import init_database
from app.runtime.rag_runtime import RagRuntime, RagUnavailable


@pytest.mark.asyncio
async def test_rag_runtime_warms_in_background_and_stays_ready(monkeypatch):
    init_database()
    monkeypatch.setattr(get_settings(), "rag_preload_enabled", True)
    embedding_started = asyncio.Event()
    release_embedding = asyncio.Event()
    reranker_warmups: list[bool] = []

    async def embeddings(_client, _texts, *, unload_local=True):
        assert unload_local is False
        embedding_started.set()
        await release_embedding.wait()
        return [[0.0]]

    async def unload(_client):
        return None

    monkeypatch.setattr(ModelClient, "embeddings", embeddings)
    monkeypatch.setattr(ModelClient, "unload", unload)
    monkeypatch.setattr(
        "app.runtime.rag_runtime.reranker.warmup",
        lambda: reranker_warmups.append(True),
    )
    monkeypatch.setattr("app.runtime.rag_runtime.reranker.unload", lambda: None)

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
    assert reranker_warmups == [True]
    await runtime.stop()


@pytest.mark.asyncio
async def test_rag_runtime_failure_does_not_raise_from_background_start(monkeypatch):
    init_database()
    monkeypatch.setattr(get_settings(), "rag_preload_enabled", True)

    async def fail(_client, _texts, *, unload_local=True):
        del unload_local
        raise RuntimeError("embedding offline")

    monkeypatch.setattr(ModelClient, "embeddings", fail)
    runtime = RagRuntime()
    runtime.start_background()

    with pytest.raises(RagUnavailable, match="embedding offline"):
        await runtime.wait_ready()
    assert runtime.status.state == "failed"
