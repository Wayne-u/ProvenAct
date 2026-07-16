from __future__ import annotations

import asyncio
import re
import time
from collections import defaultdict
from collections.abc import Callable
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...ingestion.chunking import token_count, truncate_tokens
from ...persistence.models import KnowledgeBase, ModelProfile
from ...persistence.vector_store import VectorStore
from ...runtime.context import context_limits
from ...runtime.inference import local_inference_slot
from ..models.client import ModelClient
from .folders import scoped_document_ids
from .local_reranker import reranker
from .query_planning import _default_chat, _plan_query
from .schemas import RetrievalHit, RetrievalTrace, SelectedEvidence

settings = get_settings()
def fuse_results(result_sets: list[tuple[list[dict], list[dict]]], k: int = 60) -> list[dict]:
    merged: dict[str, dict] = {}
    ranks: dict[str, dict[str, int]] = defaultdict(dict)
    for query_index, (vector, fts) in enumerate(result_sets):
        for source, items in (("vector", vector), ("fts", fts)):
            for rank, item in enumerate(items, start=1):
                hit = merged.setdefault(item["chunk_id"], dict(item))
                ranks[item["chunk_id"]][f"{source}_{query_index}"] = rank
                hit["rrf_score"] = hit.get("rrf_score", 0.0) + 1.0 / (k + rank)
                current = hit.get(f"{source}_rank")
                if current is None or rank < current:
                    hit[f"{source}_rank"] = rank
                    score_name = "vector_score" if source == "vector" else "fts_score"
                    raw_name = "_distance" if source == "vector" else "_score"
                    raw_value = float(item.get(raw_name, 0.0))
                    hit[score_name] = 1.0 - raw_value if source == "vector" else raw_value
    return sorted(merged.values(), key=lambda item: item["rrf_score"], reverse=True)[:80]


def _shingles(text: str, size: int = 5) -> set[str]:
    value = re.sub(r"\s+", "", text).casefold()
    return {value[index : index + size] for index in range(max(1, len(value) - size + 1))}


def near_duplicate(left: str, right: str) -> bool:
    a, b = _shingles(left), _shingles(right)
    return bool(a and b) and len(a & b) / len(a | b) >= 0.85


def _highly_repetitive(candidates: list[dict]) -> bool:
    items = candidates[:10]
    if len(items) < 6:
        return False
    unique: list[dict] = []
    for item in items:
        if any(
            item["parent_id"] == existing["parent_id"]
            or near_duplicate(item["text"], existing["text"])
            for existing in unique
        ):
            continue
        unique.append(item)
    return len(unique) * 2 <= len(items)


def _evidence_budget(
    profile: ModelProfile | None,
    intent: str,
    policy: str = "adaptive",
) -> int:
    settings = get_settings()
    budget = (
        context_limits(profile, intent).evidence_tokens
        if profile
        else settings.chat_evidence_budgets["standard"]
    )
    return max(4000, budget // 2) if policy == "economy" else budget


def _hit(item: dict) -> RetrievalHit:
    return RetrievalHit(
        **{
            **item,
            "section": item.get("heading_path") or None,
            "page": item.get("page_start"),
        }
    )


def _select_evidence(
    store: VectorStore,
    knowledge_base_id: str,
    candidates: list[dict],
    intent: str,
    budget: int,
) -> list[SelectedEvidence]:
    parent_rows = store.parents(
        knowledge_base_id, list(dict.fromkeys(item["parent_id"] for item in candidates))
    )
    selected: list[SelectedEvidence] = []
    document_counts: dict[str, int] = defaultdict(int)
    per_document = 2 if intent == "comparison" else 3
    used_tokens = 0
    seen_parents: set[str] = set()
    ordered = candidates
    if intent == "comparison":
        leading: list[dict] = []
        seen_documents: set[str] = set()
        for item in candidates:
            if item["document_id"] not in seen_documents:
                leading.append(item)
                seen_documents.add(item["document_id"])
                if len(leading) == 3:
                    break
        leading_ids = {item["chunk_id"] for item in leading}
        ordered = leading + [item for item in candidates if item["chunk_id"] not in leading_ids]
    for item in ordered:
        if (
            item["parent_id"] in seen_parents
            or document_counts[item["document_id"]] >= per_document
        ):
            continue
        remaining = budget - used_tokens
        if remaining < 150:
            break
        parent = parent_rows.get(item["parent_id"])
        parent_text = parent["text"] if parent else ""
        support = (
            parent_text
            if parent_text and token_count(parent_text) <= min(1800, remaining)
            else item["text"]
        )
        if any(near_duplicate(support, existing.support_text) for existing in selected):
            continue
        support = truncate_tokens(support, remaining)
        size = token_count(support)
        selected.append(
            SelectedEvidence(**_hit(item).model_dump(), support_text=support, token_count=size)
        )
        used_tokens += size
        seen_parents.add(item["parent_id"])
        document_counts[item["document_id"]] += 1
    return selected


async def retrieve(
    session: Session,
    knowledge_base_id: str,
    query: str,
    history: list[dict[str, str]] | None = None,
    rerank: Callable[[str, list[str]], list[float]] | None = None,
    chat_profile_id: str | None = None,
    planner_profile_id: str | None = None,
    retrieval_folder_ids: list[str] | None = None,
    retrieval_tag_ids: list[str] | None = None,
    budget_policy: str = "adaptive",
    deterministic: bool = False,
    document_ids: list[str] | None = None,
    evidence_budget: int | None = None,
) -> RetrievalTrace:
    started = time.perf_counter()
    timings: dict[str, int] = {}
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if not kb:
        raise ValueError("知识库不存在")
    embedding_profile = session.get(ModelProfile, kb.embedding_profile_id)
    if (
        not embedding_profile
        or embedding_profile.kind != "embedding"
        or not embedding_profile.is_enabled
    ):
        raise ValueError("知识库没有有效的 Embedding 配置")
    chat_profile = (
        session.get(ModelProfile, chat_profile_id) if chat_profile_id else _default_chat(session)
    )
    mark = time.perf_counter()
    if deterministic:
        plan = {
            "mode": "single",
            "intent": "fact",
            "standalone_question": query,
            "queries": [query],
            "required_source_count": 1,
        }
        model_calls = []
    else:
        plan, model_calls = await _plan_query(
            session,
            kb,
            query,
            history,
            chat_profile,
            planner_profile_id,
        )
    timings["planner_ms"] = int((time.perf_counter() - mark) * 1000)
    scoped_ids = scoped_document_ids(
        session,
        knowledge_base_id,
        retrieval_folder_ids or [],
        retrieval_tag_ids or [],
    )
    if document_ids is None:
        document_ids = scoped_ids
    else:
        allowed = set(scoped_ids or [])
        document_ids = [document_id for document_id in document_ids if document_id in allowed]
    store = VectorStore(settings.lance_dir)

    async def candidates_for(current_plan: dict) -> list[dict]:
        vectors = await ModelClient(embedding_profile).embeddings(
            current_plan["queries"], unload_local=False
        )

        async def search_one(text: str, vector: list[float]):
            return await asyncio.gather(
                asyncio.to_thread(
                    store.vector_search,
                    knowledge_base_id,
                    vector,
                    30,
                    document_ids,
                ),
                asyncio.to_thread(
                    store.fts_search,
                    knowledge_base_id,
                    text,
                    30,
                    document_ids,
                ),
            )

        result_sets = await asyncio.gather(
            *(
                search_one(text, vector)
                for text, vector in zip(current_plan["queries"], vectors, strict=True)
            )
        )
        return fuse_results([(items[0], items[1]) for items in result_sets])

    async def rerank_candidates(items: list[dict], question: str) -> list[dict]:
        ranked = items[:30]
        scorer = rerank or reranker.score
        if rerank is None:
            async with local_inference_slot():
                scores = await asyncio.to_thread(
                    scorer, question, [item["text"] for item in ranked]
                )
        else:
            scores = await asyncio.to_thread(scorer, question, [item["text"] for item in ranked])
        for item, score in zip(ranked, scores, strict=True):
            item["rerank_score"] = score
        ranked.sort(key=lambda item: item["rerank_score"], reverse=True)
        return ranked

    mark = time.perf_counter()
    fused = await candidates_for(plan)
    timings["retrieval_ms"] = int((time.perf_counter() - mark) * 1000)
    mark = time.perf_counter()
    rerank_items = await rerank_candidates(fused, plan["standalone_question"])
    timings["rerank_ms"] = int((time.perf_counter() - mark) * 1000)
    qualified = [
        item for item in rerank_items if item["rerank_score"] >= kb.evidence_threshold
    ]
    required_sources = max(
        plan["required_source_count"], 3 if plan["intent"] == "comparison" else 1
    )
    weak_single = plan["mode"] == "single" and (
        not qualified
        or _highly_repetitive(rerank_items)
        or len({item["document_id"] for item in qualified}) < required_sources
    )
    if weak_single and not deterministic:
        mark = time.perf_counter()
        retry_plan, retry_calls = await _plan_query(
            session,
            kb,
            query,
            history,
            chat_profile,
            planner_profile_id,
            force=True,
        )
        model_calls.extend(retry_calls)
        timings["planner_ms"] += int((time.perf_counter() - mark) * 1000)
        if retry_plan["queries"] != plan["queries"]:
            plan = retry_plan
            mark = time.perf_counter()
            fused = await candidates_for(plan)
            timings["retrieval_ms"] += int((time.perf_counter() - mark) * 1000)
            mark = time.perf_counter()
            rerank_items = await rerank_candidates(fused, plan["standalone_question"])
            timings["rerank_ms"] += int((time.perf_counter() - mark) * 1000)
    mark = time.perf_counter()
    eligible = (
        rerank_items
        if deterministic
        else [item for item in rerank_items if item["rerank_score"] >= kb.evidence_threshold]
    )
    selected = _select_evidence(
        store,
        knowledge_base_id,
        eligible,
        plan["intent"],
        evidence_budget or _evidence_budget(chat_profile, plan["intent"], budget_policy),
    )
    timings["selection_ms"] = int((time.perf_counter() - mark) * 1000)
    return RetrievalTrace(
        original_query=query,
        standalone_question=plan["standalone_question"],
        route=plan["mode"],
        intent=plan["intent"],
        subqueries=plan["queries"],
        candidates=[_hit(item) for item in rerank_items],
        selected_evidence=selected,
        model_calls=model_calls,
        timings=timings,
        elapsed_ms=int((time.perf_counter() - started) * 1000),
    )
