from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import re
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from typing import Annotated, Literal

os.environ.setdefault("OPENBLAS_NUM_THREADS", "4")
os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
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
from .reranker_worker import move_to_cpu as move_reranker_to_cpu
from .reranker_worker import score as score_in_worker


settings = get_settings()
CONTEXTUAL_MARKERS = (
    "它",
    "这些",
    "那些",
    "上述",
    "前者",
    "后者",
    "这个",
    "那个",
    "继续",
    "刚才",
)


class QueryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    mode: Literal["single", "multi"]
    intent: Literal["fact", "summary", "comparison", "procedural", "code", "exploratory"]
    standalone_question: str = Field(min_length=1)
    queries: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1, max_length=4)
    required_source_count: int = Field(ge=1, le=4)

    @model_validator(mode="after")
    def validate_query_count(self) -> QueryPlan:
        count = len(self.queries)
        if (self.mode == "single" and count != 1) or (self.mode == "multi" and count < 2):
            raise ValueError("single 必须包含 1 条查询，multi 必须包含 2 到 4 条查询")
        if len({query.casefold() for query in self.queries}) != len(self.queries):
            raise ValueError("queries 不能包含重复查询")
        if self.mode == "multi" and self.standalone_question.casefold() not in {
            query.casefold() for query in self.queries
        }:
            raise ValueError("multi 的 queries 必须包含 standalone_question")
        return self


def _available_commit_bytes() -> int | None:
    if os.name != "nt":
        return None
    import ctypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_ulong),
            ("memory_load", ctypes.c_ulong),
            ("total_physical", ctypes.c_ulonglong),
            ("available_physical", ctypes.c_ulonglong),
            ("commit_limit", ctypes.c_ulonglong),
            ("available_commit", ctypes.c_ulonglong),
            ("total_virtual", ctypes.c_ulonglong),
            ("available_virtual", ctypes.c_ulonglong),
            ("available_extended_virtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return 0
    return int(status.available_commit)


def _commit_error(available: int, required: int, component: str) -> MemoryError:
    return MemoryError(
        f"Windows 可提交内存仅 {available / 1024**3:.1f}GB，"
        f"安全加载 {component} 至少需要 {required / 1024**3:.1f}GB；"
        "请启用或扩大系统页文件后重试"
    )


class LocalReranker:
    def __init__(
        self,
        model_name: str,
        device: str,
        batch_size: int,
        cuda_memory_fraction: float,
        gpu_min_commit_bytes: int,
        gpu_idle_seconds: float,
        cpu_min_commit_bytes: int,
        embedding_min_commit_bytes: int,
        idle_timeout_seconds: int,
        commit_available: Callable[[], int | None] = _available_commit_bytes,
    ):
        self.model_name = model_name
        self.device = device
        self.batch_size = batch_size
        self.cuda_memory_fraction = cuda_memory_fraction
        self.gpu_min_commit_bytes = gpu_min_commit_bytes
        self.gpu_idle_seconds = gpu_idle_seconds
        self.cpu_min_commit_bytes = cpu_min_commit_bytes
        self.embedding_min_commit_bytes = embedding_min_commit_bytes
        self.idle_timeout_seconds = idle_timeout_seconds
        self.commit_available = commit_available
        self._executor: ProcessPoolExecutor | None = None
        self._lock = threading.Lock()
        self._tier: Literal["unloaded", "gpu", "cpu"] = "unloaded"
        self._demote_timer: threading.Timer | None = None
        self._unload_timer: threading.Timer | None = None
        self._timer_generation = 0

    def score(self, query: str, texts: list[str]) -> list[float]:
        if not texts:
            return []
        with self._lock:
            available = self.commit_available()
            required = (
                self.gpu_min_commit_bytes
                if self._executor is None and self.device.startswith("cuda")
                else self.cpu_min_commit_bytes
                if self._executor is None
                else self.embedding_min_commit_bytes
                if self._tier == "cpu"
                else 1024**3
            )
            if available is not None and available < required:
                self._cancel_timers_locked()
                self._shutdown_worker_locked()
                raise _commit_error(available, required, "reranker")
            try:
                if self._executor is None:
                    self._executor = ProcessPoolExecutor(
                        max_workers=1,
                        mp_context=multiprocessing.get_context("spawn"),
                    )
                values = self._executor.submit(
                    score_in_worker,
                    self.model_name,
                    self.device,
                    self.batch_size,
                    self.cuda_memory_fraction,
                    query,
                    texts,
                ).result()
                self._tier = "gpu" if self.device.startswith("cuda") else "cpu"
            except Exception:
                self._cancel_timers_locked()
                self._shutdown_worker_locked()
                raise
            self._schedule_idle_locked()
            return values

    def prepare_for_cpu_embedding(self) -> None:
        with self._lock:
            available = self.commit_available()
            if self._executor is not None and (
                available is not None and available < self.embedding_min_commit_bytes
            ):
                self._cancel_timers_locked()
                self._shutdown_worker_locked()
                available = self.commit_available()
            elif self._executor is not None:
                self._schedule_idle_locked()
            if available is not None and available < self.embedding_min_commit_bytes:
                raise _commit_error(
                    available,
                    self.embedding_min_commit_bytes,
                    "Agent embedding",
                )

    def unload(self) -> None:
        with self._lock:
            self._cancel_timers_locked()
            self._shutdown_worker_locked()

    def _cancel_timers_locked(self) -> None:
        self._timer_generation += 1
        if self._demote_timer is not None:
            self._demote_timer.cancel()
            self._demote_timer = None
        if self._unload_timer is not None:
            self._unload_timer.cancel()
            self._unload_timer = None

    def _schedule_idle_locked(self) -> None:
        self._cancel_timers_locked()
        generation = self._timer_generation
        if self._tier == "gpu" and self.gpu_idle_seconds > 0:
            self._demote_timer = threading.Timer(
                self.gpu_idle_seconds,
                self._demote_if_idle,
                args=(generation,),
            )
            self._demote_timer.daemon = True
            self._demote_timer.start()
        if self.idle_timeout_seconds > 0:
            self._unload_timer = threading.Timer(
                self.idle_timeout_seconds,
                self._unload_if_idle,
                args=(generation,),
            )
            self._unload_timer.daemon = True
            self._unload_timer.start()

    def _demote_if_idle(self, generation: int) -> None:
        with self._lock:
            if generation != self._timer_generation or self._tier != "gpu":
                return
            self._demote_timer = None
            available = self.commit_available()
            if available is not None and available < self.cpu_min_commit_bytes:
                self._cancel_timers_locked()
                self._shutdown_worker_locked()
                return
            try:
                self._executor.submit(move_reranker_to_cpu).result()
                self._tier = "cpu"
            except Exception:
                self._cancel_timers_locked()
                self._shutdown_worker_locked()

    def _unload_if_idle(self, generation: int) -> None:
        with self._lock:
            if generation != self._timer_generation:
                return
            self._cancel_timers_locked()
            self._shutdown_worker_locked()

    def _shutdown_worker_locked(self) -> None:
        self._tier = "unloaded"
        if self._executor is None:
            return
        executor = self._executor
        self._executor = None
        executor.shutdown(wait=True, cancel_futures=True)


reranker = LocalReranker(
    settings.reranker_model,
    settings.reranker_device,
    settings.reranker_batch_size,
    settings.reranker_cuda_memory_fraction,
    int(settings.reranker_gpu_min_commit_gb * 1024**3),
    settings.reranker_gpu_idle_seconds,
    int(settings.reranker_cpu_min_commit_gb * 1024**3),
    int(settings.agent_embedding_min_commit_gb * 1024**3),
    settings.reranker_idle_timeout_seconds,
)


def _default_chat(session: Session) -> ModelProfile | None:
    return session.scalar(
        select(ModelProfile).where(ModelProfile.kind == "chat", ModelProfile.is_default.is_(True))
    )


def _is_contextual(query: str) -> bool:
    return any(marker in query for marker in CONTEXTUAL_MARKERS) or bool(
        re.search(
            r"其(?:中|优势|缺点|特点|作用|实现|结果)|"
            r"该(?:方法|方案|组件|文档|问题|结论|系统)",
            query,
        )
    )


def _standalone(query: str, history: list[dict[str, str]] | None) -> str:
    if not history:
        return query
    if not _is_contextual(query):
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
        "差异",
        "调用链",
        "调用关系",
        "依赖关系",
        "跨文件",
        "多个",
        "多种",
        "多方案",
        "多组件",
        "多资料",
        "多来源",
    )
    compound = query.count("？") + query.count("?") > 1 or bool(
        re.search(r"以及|并且|同时|分别|各自", query)
    )
    source_request = bool(
        re.search(
            r"(?:多(?:个|份)?|(?:至少)?[两二三四2-4](?:个|份)?).{0,3}(?:来源|资料|文档)",
            query,
        )
    )
    contextual = bool(history) and _is_contextual(query)
    return any(marker in query for marker in markers) or compound or source_request or contextual


def _validate_plan(raw: str) -> dict:
    return QueryPlan.model_validate_json(raw).model_dump()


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
        + "比较问题在资料可用时 required_source_count 设为3；用户明确要求来源数量时按要求设置，最大4。"
        + "multi 的 queries 必须把 standalone_question 原样作为第一条，其余位置放子查询。"
        + "intent 必须选择最贴近交付形式的一项。字段不得缺失或增加，只返回JSON："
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
        return _validate_plan(raw), model_calls
    except ValidationError as exc:
        repaired, repair_usage = await client.complete_with_usage(
            [
                {
                    "role": "system",
                    "content": (
                        "修正为严格合法JSON，不要解释。只能包含 mode、intent、"
                        "standalone_question、queries、required_source_count；"
                        "multi 的 queries 必须包含 standalone_question。"
                    ),
                },
                {"role": "user", "content": f"校验错误：{exc}\n原输出：{raw}"},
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
        try:
            return _validate_plan(repaired), model_calls
        except ValidationError as exc:
            raise ValueError(f"查询规划修正后仍不符合严格结构：{exc}") from exc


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
    local_embedding_num_gpu: int | None = None,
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
        if embedding_profile.is_local and local_embedding_num_gpu == 0:
            await asyncio.to_thread(reranker.prepare_for_cpu_embedding)
        vectors = await ModelClient(embedding_profile).embeddings(
            current_plan["queries"], local_num_gpu=local_embedding_num_gpu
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
    mark = time.perf_counter()
    selected = _select_evidence(
        store,
        knowledge_base_id,
        [item for item in rerank_items if item["rerank_score"] >= kb.evidence_threshold],
        plan["intent"],
        _evidence_budget(chat_profile, plan["intent"], budget_policy),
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
