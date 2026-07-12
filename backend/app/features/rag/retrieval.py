from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from collections.abc import Callable

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...config import get_settings
from ...model_client import ModelClient
from ...models import KnowledgeBase, ModelProfile
from ...schemas import RetrievalHit, RetrievalTrace
from ...vector_store import VectorStore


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
    def __init__(self, model_name: str, device: str, batch_size: int):
        self.model_name = model_name
        self.device = device
        self.batch_size = batch_size
        self._model = None

    def score(self, query: str, texts: list[str]) -> list[float]:
        if not texts:
            return []
        if self.device.startswith("cuda"):
            result = subprocess.run(
                [sys.executable, "-m", "app.reranking_worker"],
                input=json.dumps(
                    {
                        "model_name": self.model_name,
                        "device": self.device,
                        "batch_size": self.batch_size,
                        "query": query,
                        "texts": texts,
                    }
                ),
                text=True,
                encoding="utf-8",
                capture_output=True,
                check=False,
            )
            log_path = get_settings().log_dir / "reranking.log"
            if result.stderr:
                with log_path.open("a", encoding="utf-8") as log:
                    log.write(result.stderr)
            if result.returncode:
                raise RuntimeError(
                    f"Reranker 进程失败（退出码 {result.returncode}），详见 {log_path}"
                )
            return [float(value) for value in json.loads(result.stdout)]
        if self._model is None:
            from sentence_transformers import CrossEncoder

            model_kwargs = None
            if self.device.startswith("cuda"):
                import torch

                model_kwargs = {"torch_dtype": torch.float16}
            self._model = CrossEncoder(
                self.model_name,
                device=self.device,
                model_kwargs=model_kwargs,
            )
        values = self._model.predict(
            [(query, text) for text in texts],
            batch_size=self.batch_size,
            show_progress_bar=False,
        )
        array = np.asarray(values).reshape(-1)
        return [float(value) for value in array]


settings = get_settings()
reranker = LocalReranker(
    settings.reranker_model,
    settings.reranker_device,
    settings.reranker_batch_size,
)


async def rewrite_query(
    _session: Session, query: str, history: list[dict[str, str]] | None
) -> str:
    if not history:
        return query
    previous_query = next(
        (
            item["content"]
            for item in reversed(history)
            if item["role"] == "user" and len(item["content"]) >= 20
        ),
        "",
    )
    contextual = len(query) < 30 or any(
        marker in query for marker in ("它", "这些", "上述", "前者", "后者", "这个")
    )
    return f"{previous_query}\n{query}" if contextual and previous_query else query


async def retrieve(
    session: Session,
    knowledge_base_id: str,
    query: str,
    history: list[dict[str, str]] | None = None,
    rerank: Callable[[str, list[str]], list[float]] | None = None,
    chat_profile_id: str | None = None,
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
    await ModelClient(profile).unload()
    chat_profile = session.scalar(
        select(ModelProfile).where(
            ModelProfile.kind == "chat", ModelProfile.is_default.is_(True)
        )
    )
    if chat_profile and chat_profile.model != profile.model:
        await ModelClient(chat_profile).unload()
    selected_chat_profile = session.get(ModelProfile, chat_profile_id) if chat_profile_id else None
    if selected_chat_profile and (
        not chat_profile or selected_chat_profile.id != chat_profile.id
    ):
        await ModelClient(selected_chat_profile).unload()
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
