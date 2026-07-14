import pytest

from app.features.rag.evaluation import ndcg_at_k, recall_at_k, reciprocal_rank


def test_retrieval_metrics():
    retrieved = ["x", "b", "a", "z"]
    relevant = {"a", "b"}
    assert recall_at_k(retrieved, relevant, 2) == 0.5
    assert recall_at_k(retrieved, relevant, 3) == 1.0
    assert reciprocal_rank(retrieved, relevant) == 0.5
    assert ndcg_at_k(retrieved, relevant, 3) == pytest.approx(0.6934, rel=1e-3)
