from app.features.rag.retrieval import reciprocal_rank_fusion


def test_rrf_rewards_hits_from_both_legs():
    vector = [
        {"chunk_id": "a", "text": "a", "_distance": 0.1},
        {"chunk_id": "b", "text": "b", "_distance": 0.2},
    ]
    fts = [
        {"chunk_id": "b", "text": "b", "_score": 2.0},
        {"chunk_id": "c", "text": "c", "_score": 1.0},
    ]
    results = reciprocal_rank_fusion(vector, fts)
    assert results[0]["chunk_id"] == "b"
    assert results[0]["vector_rank"] == 2
    assert results[0]["fts_rank"] == 1
