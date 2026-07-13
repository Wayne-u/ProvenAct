from __future__ import annotations

import asyncio
import gc
import json
import os
import re
import time
from collections import defaultdict
from collections.abc import Callable

os.environ.setdefault("OPENBLAS_NUM_THREADS", "4")
os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...chunking import token_count, truncate_tokens
from ...config import get_settings
from ...model_budget import chat_budget
from ...model_client import ModelClient
from ...models import KnowledgeBase, ModelProfile
from ...schemas import RetrievalHit, RetrievalTrace, SelectedEvidence
from ...vector_store import VectorStore
from .folders import scoped_document_ids


settings = get_settings()


class LocalReranker:
    def __init__(
        self, model_name: str, device: str, batch_size: int, cuda_memory_fraction: float
    ):
        self.model_name = model_name
        self.device = device
        self.batch_size = batch_size
        self.cuda_memory_fraction = cuda_memory_fraction
        self._model = None

    def score(self, query: str, texts: list[str]) -> list[float]:
        if not texts:
            return []
        use_cuda = self.device.startswith("cuda")
        if use_cuda:
            import torch

            torch.cuda.set_per_process_memory_fraction(self.cuda_memory_fraction)
        try:
            if self._model is None:
                from sentence_transformers import CrossEncoder

                options = {"max_length": 512}
                if use_cuda:
                    options["model_kwargs"] = {
                        "torch_dtype": torch.float16,
                        "low_cpu_mem_usage": True,
                    }
                self._model = CrossEncoder(self.model_name, device=self.device, **options)
            elif use_cuda:
                self._model.model.to(self.device)
            values = self._model.predict(
                [(query, text) for text in texts],
                batch_size=self.batch_size,
                show_progress_bar=False,
            )
            return [float(value) for value in np.asarray(values).reshape(-1)]
        finally:
            if use_cuda and self._model is not None:
                self._model.model.to("cpu")
                gc.collect()
                torch.cuda.empty_cache()


reranker = LocalReranker(
    settings.reranker_model,
    settings.reranker_device,
    settings.reranker_batch_size,
    settings.reranker_cuda_memory_fraction,
)


def _default_chat(session: Session) -> ModelProfile | None:
    return session.scalar(
        select(ModelProfile).where(ModelProfile.kind == "chat", ModelProfile.is_default.is_(True))
    )


def _standalone(query: str, history: list[dict[str, str]] | None) -> str:
    if not history:
        return query
    contextual = len(query) < 30 or any(
        marker in query for marker in ("它", "这些", "上述", "前者", "后者", "这个", "继续")
    )
    if not contextual:
        return query
    previous = next((item["content"] for item in reversed(history) if item["role"] == "user"), "")
    return f"{previous}\n追问：{query}" if previous else query


def _needs_plan(query: str, history: list[dict[str, str]] | None) -> bool:
    markers = (
        "比较",
        "对比",
        "综合",
        "总结",
        "改进空间",
        "分别",
        "异同",
        "调用链",
        "跨文件",
        "多个",
    )
    return any(marker in query for marker in markers) or (
        bool(history) and any(marker in query for marker in ("它", "这些", "上述", "继续"))
    )


def _validate_plan(raw: str, query: str) -> dict:
    match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    if not match:
        raise ValueError("规划模型未返回 JSON")
    value = json.loads(match.group(0))
    mode = value.get("mode")
    queries = [str(item).strip() for item in value.get("queries", []) if str(item).strip()][:4]
    if mode not in {"single", "multi"} or not queries:
        raise ValueError("查询计划缺少 mode 或 queries")
    return {
        "mode": mode,
        "intent": str(value.get("intent") or "exploratory"),
        "standalone_question": str(value.get("standalone_question") or query).strip(),
        "queries": queries,
        "required_source_count": max(1, min(5, int(value.get("required_source_count", 1)))),
    }


async def _plan_query(
    session: Session,
    kb: KnowledgeBase,
    query: str,
    history: list[dict[str, str]] | None,
    selected_profile: ModelProfile | None,
    planner_profile_id: str | None = None,
    force: bool = False,
) -> tuple[dict, list[dict]]:
    standalone = _standalone(query, history)
    if not force and not _needs_plan(query, history):
        return {
            "mode": "single",
            "intent": "fact",
            "standalone_question": standalone,
            "queries": [standalone],
            "required_source_count": 1,
        }, []
    profile = (
        session.get(ModelProfile, planner_profile_id or kb.planner_profile_id)
        if planner_profile_id or kb.planner_profile_id
        else selected_profile or _default_chat(session)
    )
    if not profile or profile.kind != "chat":
        raise ValueError("知识库没有有效的查询规划模型")
    prompt = (
        "把当前问题改写成脱离聊天记录也能理解的独立检索问题。"
        "只补全历史中已经明确出现的指代，不得扩大研究范围或编造实体、文献和结论。"
        "简单事实保持单查询；只有问题包含多个对象、比较维度或首次检索不足时才拆分，最多4个查询。"
        + ("首次单查询证据不足，请改用同义术语或拆分原问题，不得改换主题。" if force else "")
        + "intent 必须选择最贴近交付形式的一项。只返回JSON："
        '{"mode":"single|multi","intent":"fact|summary|comparison|procedural|code|exploratory",'
        '"standalone_question":"...","queries":["..."],"required_source_count":1}。\n'
        f"历史：{json.dumps(history or [], ensure_ascii=False)}\n问题：{query}"
    )
    client = ModelClient(profile)
    raw, usage = await client.complete_with_usage(
        [
            {"role": "system", "content": "你是检索查询规划器。"},
            {"role": "user", "content": prompt},
        ],
        temperature=0,
        max_tokens=600,
        thinking_enabled=False,
        response_format={"type": "json_object"},
    )
    model_calls = [
        {
            "budget_type": "retrieval_plan",
            "output_limit": 600,
            "model": profile.model,
            **usage,
        }
    ]
    try:
        return _validate_plan(raw, standalone), model_calls
    except (ValueError, json.JSONDecodeError):
        repaired, repair_usage = await client.complete_with_usage(
            [
                {"role": "system", "content": "修正为严格合法JSON，不要解释。"},
                {"role": "user", "content": raw},
            ],
            temperature=0,
            max_tokens=600,
            thinking_enabled=False,
            response_format={"type": "json_object"},
        )
        model_calls.append(
            {
                "budget_type": "retrieval_plan_repair",
                "output_limit": 600,
                "model": profile.model,
                **repair_usage,
            }
        )
        return _validate_plan(repaired, standalone), model_calls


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


def _evidence_budget(
    profile: ModelProfile | None,
    intent: str,
    policy: str = "adaptive",
) -> int:
    budget = chat_budget(profile.context_window if profile else None, intent).evidence_tokens
    if policy == "local_12k":
        return min(5_500, budget)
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
        parent = parent_rows.get(item["parent_id"])
        support = parent["text"] if parent else item["text"]
        if any(near_duplicate(support, existing.support_text) for existing in selected):
            continue
        remaining = budget - used_tokens
        if remaining < 150:
            break
        support = truncate_tokens(support, remaining)
        size = token_count(support)
        selected.append(
            SelectedEvidence(**_hit(item).model_dump(), support_text=support, token_count=size)
        )
        used_tokens += size
        seen_parents.add(item["parent_id"])
        document_counts[item["document_id"]] += 1
    return selected


def trim_trace_evidence(trace: RetrievalTrace, budget: int) -> RetrievalTrace:
    selected: list[SelectedEvidence] = []
    remaining = budget
    for item in trace.selected_evidence:
        if remaining < 150:
            break
        support = truncate_tokens(item.support_text, remaining)
        size = token_count(support)
        selected.append(item.model_copy(update={"support_text": support, "token_count": size}))
        remaining -= size
    return trace.model_copy(update={"selected_evidence": selected})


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
) -> RetrievalTrace:
    started = time.perf_counter()
    timings: dict[str, int] = {}
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if not kb:
        raise ValueError("知识库不存在")
    embedding_profile = session.get(ModelProfile, kb.embedding_profile_id)
    if not embedding_profile or embedding_profile.kind != "embedding":
        raise ValueError("知识库没有有效的 Embedding 配置")
    chat_profile = (
        session.get(ModelProfile, chat_profile_id) if chat_profile_id else _default_chat(session)
    )
    mark = time.perf_counter()
    plan, model_calls = await _plan_query(
        session,
        kb,
        query,
        history,
        chat_profile,
        planner_profile_id,
    )
    timings["planner_ms"] = int((time.perf_counter() - mark) * 1000)
    document_ids = scoped_document_ids(
        session,
        knowledge_base_id,
        retrieval_folder_ids or [],
        retrieval_tag_ids or [],
    )
    store = VectorStore(settings.lance_dir)

    async def candidates_for(current_plan: dict) -> list[dict]:
        vectors = await ModelClient(embedding_profile).embeddings(current_plan["queries"])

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
    weak_single = plan["mode"] == "single" and (
        not rerank_items or rerank_items[0]["rerank_score"] < kb.evidence_threshold
    )
    if weak_single:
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
    selected = _select_evidence(
        store,
        knowledge_base_id,
        [item for item in rerank_items if item["rerank_score"] >= kb.evidence_threshold],
        plan["intent"],
        _evidence_budget(chat_profile, plan["intent"], budget_policy),
    )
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
