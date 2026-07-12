from app.features.rag.retrieval import fuse_results, trim_trace_evidence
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
