from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .model_client import ModelClient
from .models import KnowledgeBase, ModelProfile
from .schemas import RetrievalHit, RetrievalTrace
from .vector_store import VectorStore


def reciprocal_rank_fusion(
    vector_results: list[dict], fts_results: list[dict], k: int = 60
) -> list[dict]:
    merged: dict[str, dict] = {}
    for rank, item in enumerate(vector_results, start=1):
        hit = merged.setdefault(item["chunk_id"], dict(item))
        hit["vector_rank"] = rank
        hit["vector_score"] = 1.0 - float(item.get("_distance", 1.0))
        hit["rrf_score"] = hit.get("rrf_score", 0.0) + 1.0 / (k + rank)
    for rank, item in enumerate(fts_results, start=1):
        hit = merged.setdefault(item["chunk_id"], dict(item))
        hit["fts_rank"] = rank
        hit["fts_score"] = float(item.get("_score", 0.0))
        hit["rrf_score"] = hit.get("rrf_score", 0.0) + 1.0 / (k + rank)
    return sorted(merged.values(), key=lambda item: item["rrf_score"], reverse=True)


class LocalReranker:
    def __init__(self, model_name: str, device: str):
        self.model_name = model_name
        self.device = device
        self._model = None

    def score(self, query: str, texts: list[str]) -> list[float]:
        if not texts:
            return []
        if self._model is None:
            from sentence_transformers import CrossEncoder

            self._model = CrossEncoder(self.model_name, device=self.device)
        values = self._model.predict([(query, text) for text in texts])
        array = np.asarray(values).reshape(-1)
        return [float(value) for value in array]


settings = get_settings()
reranker = LocalReranker(settings.reranker_model, settings.reranker_device)


async def rewrite_query(
    session: Session, query: str, history: list[dict[str, str]] | None
) -> str:
    if not history:
        return query
    profile = session.scalar(
        select(ModelProfile).where(ModelProfile.kind == "chat", ModelProfile.is_default.is_(True))
    )
    if not profile:
        return query
    client = ModelClient(profile)
    transcript = "\n".join(f"{item['role']}: {item['content']}" for item in history[-6:])
    rewritten = await client.complete(
        [
            {
                "role": "system",
                "content": "把用户最后的问题改写成可独立检索的问题。只输出改写后的问题，不回答。",
            },
            {"role": "user", "content": f"对话：\n{transcript}\n\n最新问题：{query}"},
        ],
        temperature=0,
        max_tokens=200,
    )
    return rewritten.strip() or query


async def retrieve(
    session: Session,
    knowledge_base_id: str,
    query: str,
    history: list[dict[str, str]] | None = None,
    rerank: Callable[[str, list[str]], list[float]] | None = None,
) -> RetrievalTrace:
    started = time.perf_counter()
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if not kb:
        raise ValueError("知识库不存在")
    profile = session.get(ModelProfile, kb.embedding_profile_id)
    if not profile or profile.kind != "embedding":
        raise ValueError("知识库没有有效的 Embedding 配置")
    rewritten = await rewrite_query(session, query, history)
    vector = (await ModelClient(profile).embeddings([rewritten]))[0]
    store = VectorStore(settings.lance_dir)
    vector_results, fts_results = await asyncio.gather(
        asyncio.to_thread(store.vector_search, knowledge_base_id, vector, 40),
        asyncio.to_thread(store.fts_search, knowledge_base_id, rewritten, 40),
    )
    fused = reciprocal_rank_fusion(vector_results, fts_results)[:20]
    scorer = rerank or reranker.score
    scores = await asyncio.to_thread(scorer, rewritten, [item["text"] for item in fused])
    for item, score in zip(fused, scores, strict=True):
        item["rerank_score"] = score
    fused.sort(key=lambda item: item["rerank_score"], reverse=True)
    hits = [RetrievalHit.model_validate(item) for item in fused]
    return RetrievalTrace(
        original_query=query,
        rewritten_query=rewritten,
        hits=hits,
        elapsed_ms=int((time.perf_counter() - started) * 1000),
    )

