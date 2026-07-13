import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from app.features.rag import reranker_worker
from app.features.rag.retrieval import (
    _highly_repetitive,
    _select_evidence,
    _standalone,
    _validate_plan,
    LocalReranker,
    fuse_results,
    trim_trace_evidence,
)
from app.schemas import RetrievalTrace, SelectedEvidence


def test_rrf_rewards_hits_from_both_legs():
    vector = [
        {"chunk_id": "a", "text": "a", "_distance": 0.1},
        {"chunk_id": "b", "text": "b", "_distance": 0.2},
    ]
    fts = [
        {"chunk_id": "b", "text": "b", "_score": 2.0},
        {"chunk_id": "c", "text": "c", "_score": 1.0},
    ]
    results = fuse_results([(vector, fts)])
    assert results[0]["chunk_id"] == "b"
    assert results[0]["vector_rank"] == 2
    assert results[0]["fts_rank"] == 1


def test_query_plan_is_strict_and_keeps_the_standalone_query():
    raw = json.dumps(
        {
            "mode": "multi",
            "intent": "comparison",
            "standalone_question": "比较方案 A 和方案 B",
            "queries": ["比较方案 A 和方案 B", "方案 A 的特点", "方案 B 的特点"],
            "required_source_count": 3,
        },
        ensure_ascii=False,
    )
    plan = _validate_plan(raw)

    assert plan["queries"] == ["比较方案 A 和方案 B", "方案 A 的特点", "方案 B 的特点"]
    with pytest.raises(ValueError):
        _validate_plan("规划结果：" + raw)


@pytest.mark.parametrize(
    "payload",
    [
        {
            "mode": "single",
            "intent": "unknown",
            "standalone_question": "问题",
            "queries": ["问题"],
            "required_source_count": 1,
        },
        {
            "mode": "single",
            "intent": "fact",
            "standalone_question": "问题",
            "queries": ["问题", "额外查询"],
            "required_source_count": 1,
        },
        {
            "mode": "single",
            "intent": "fact",
            "standalone_question": "问题",
            "queries": ["问题"],
            "required_source_count": 1,
            "extra": True,
        },
    ],
)
def test_query_plan_rejects_invalid_structures(payload):
    with pytest.raises(ValueError):
        _validate_plan(json.dumps(payload, ensure_ascii=False))


def test_short_independent_question_does_not_inherit_history():
    history = [{"role": "user", "content": "介绍方案 A"}]

    assert _standalone("什么是方案 B？", history) == "什么是方案 B？"
    assert _standalone("应该如何配置？", history) == "应该如何配置？"
    assert _standalone("它有什么缺点？", history).startswith("介绍方案 A\n追问：")
    assert _standalone("该方案有什么缺点？", history).startswith("介绍方案 A\n追问：")


def test_highly_repetitive_candidates_are_detected():
    candidates = [
        {
            "parent_id": f"parent-{index // 4}",
            "text": f"重复证据组 {index // 4} 的相同内容",
        }
        for index in range(10)
    ]

    assert _highly_repetitive(candidates) is True


def test_cuda_reranker_is_serialized_reused_and_released_when_idle(monkeypatch):
    state = {"active": 0, "max_active": 0, "starts": 0, "calls": 0, "shutdowns": 0}
    released = Event()

    class Future:
        def __init__(self, value):
            self.value = value

        def result(self):
            return self.value

    class Executor:
        def __init__(self, **_kwargs):
            state["starts"] += 1

        def submit(self, function, *args):
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            try:
                return Future(function(*args))
            finally:
                state["active"] -= 1

        def shutdown(self, **_kwargs):
            state["shutdowns"] += 1
            released.set()

    def fake_score(_model, _device, _batch, _fraction, _query, texts):
        state["calls"] += 1
        time.sleep(0.01)
        return [0.5] * len(texts)

    monkeypatch.setattr("app.features.rag.retrieval.ProcessPoolExecutor", Executor)
    monkeypatch.setattr("app.features.rag.retrieval.score_in_worker", fake_score)
    local = LocalReranker("test", "cuda", 2, 0.6, 0, 1, 0, 0, 0.05)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: local.score("问题", ["证据"]), range(2)))

    assert results == [[0.5], [0.5]]
    assert state["max_active"] == 1
    assert state["starts"] == 1
    assert state["calls"] == 2
    assert local._executor is not None

    assert released.wait(1)

    assert local._executor is None
    assert state["shutdowns"] == 1


def test_reranker_uses_commit_aware_gpu_cpu_unload_tiers(monkeypatch):
    gb = 1024**3
    state = {"moves": [], "devices": [], "shutdowns": 0}
    commit = {"available": 20 * gb}

    class Future:
        def __init__(self, value):
            self.value = value

        def result(self):
            return self.value

    class Executor:
        def __init__(self, **_kwargs):
            pass

        def submit(self, function, *args):
            return Future(function(*args))

        def shutdown(self, **_kwargs):
            state["shutdowns"] += 1

    def fake_score(_model, device, _batch, _fraction, _query, texts):
        state["devices"].append(device)
        return [0.5] * len(texts)

    def move_to_cpu():
        state["moves"].append("cpu")

    monkeypatch.setattr("app.features.rag.retrieval.ProcessPoolExecutor", Executor)
    monkeypatch.setattr("app.features.rag.retrieval.score_in_worker", fake_score)
    monkeypatch.setattr("app.features.rag.retrieval.move_reranker_to_cpu", move_to_cpu)

    def create(commit_available):
        return LocalReranker(
            "test",
            "cuda",
            2,
            0.6,
            10 * gb,
            60,
            6 * gb,
            4 * gb,
            180,
            commit_available=commit_available,
        )

    local = create(lambda: commit["available"])
    local.score("问题", ["证据"])
    assert local._tier == "gpu"

    local._demote_if_idle(local._timer_generation)
    assert local._tier == "cpu"
    assert state["moves"] == ["cpu"]

    local.prepare_for_cpu_embedding()
    assert local._tier == "cpu"
    assert state["moves"] == ["cpu"]
    local.unload()

    commit["available"] = 20 * gb
    constrained = create(lambda: commit["available"])
    constrained.score("问题", ["证据"])
    commit["available"] = gb
    constrained._demote_if_idle(constrained._timer_generation)

    assert constrained._tier == "unloaded"
    assert state["moves"] == ["cpu"]

    commit["available"] = 9 * gb
    blocked_gpu = create(lambda: commit["available"])
    with pytest.raises(MemoryError, match="系统页文件"):
        blocked_gpu.score("问题", ["证据"])

    commit["available"] = 20 * gb
    embedding_pressure = create(lambda: commit["available"])
    embedding_pressure.score("问题", ["证据"])
    values = iter((3 * gb, 7 * gb))
    embedding_pressure.commit_available = lambda: next(values)
    embedding_pressure.prepare_for_cpu_embedding()
    assert embedding_pressure._tier == "unloaded"

    blocked_embedding = create(lambda: 3 * gb)
    with pytest.raises(MemoryError, match="Agent embedding"):
        blocked_embedding.prepare_for_cpu_embedding()

    assert state["devices"] == ["cuda", "cuda", "cuda"]
    assert state["shutdowns"] == 3


def test_reranker_worker_keeps_model_on_gpu_until_demoted(monkeypatch):
    instances = []
    cache_releases = []
    moves = []

    class CrossEncoder:
        def __init__(self, *_args, **_kwargs):
            self.model = SimpleNamespace(to=moves.append)
            instances.append(self)

        def predict(self, pairs, **_kwargs):
            return [0.75] * len(pairs)

    torch = SimpleNamespace(
        float16="float16",
        cuda=SimpleNamespace(
            set_per_process_memory_fraction=lambda _fraction: None,
            empty_cache=lambda: cache_releases.append(True),
        ),
    )
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(
        sys.modules,
        "sentence_transformers",
        SimpleNamespace(CrossEncoder=CrossEncoder),
    )
    monkeypatch.setattr(reranker_worker, "_model", None)

    first = reranker_worker.score("reranker", "cuda", 2, 0.6, "问题", ["证据一"])
    second = reranker_worker.score("reranker", "cuda", 2, 0.6, "问题", ["证据二"])

    assert first == second == [0.75]
    assert len(instances) == 1
    assert moves == ["cuda"]
    assert len(cache_releases) == 2


def test_oversized_parent_does_not_hide_the_matched_child():
    child_text = "真正命中的关键证据"
    candidate = {
        "chunk_id": "chunk-1",
        "parent_id": "parent-1",
        "document_id": "doc-1",
        "document_name": "资料一",
        "text": child_text,
        "rerank_score": 0.9,
    }

    class Store:
        def parents(self, _knowledge_base_id, _parent_ids):
            return {"parent-1": {"text": "无关开头。" * 3000 + child_text}}

    selected = _select_evidence(Store(), "kb-1", [candidate], "fact", 1000)

    assert selected[0].support_text == child_text


def test_local_retry_trace_is_trimmed_to_its_token_budget():
    evidence = [
        SelectedEvidence(
            chunk_id=f"chunk-{index}",
            parent_id=f"parent-{index}",
            document_id=f"doc-{index}",
            document_name=f"资料 {index}",
            text="证据",
            support_text="晶振误差校准方法。" * 1000,
            token_count=1000,
        )
        for index in range(10)
    ]
    trace = RetrievalTrace(
        original_query="问题",
        standalone_question="问题",
        route="multi",
        intent="comparison",
        subqueries=["问题"],
        candidates=[],
        selected_evidence=evidence,
        elapsed_ms=1,
    )
    trimmed = trim_trace_evidence(trace, 5500)
    assert sum(item.token_count for item in trimmed.selected_evidence) <= 5500
    assert len(trimmed.selected_evidence) < len(evidence)
