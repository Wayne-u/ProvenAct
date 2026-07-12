import uuid

from app.chunking import Chunk
from app.vector_store import VectorStore


def test_vector_and_chinese_fts_search(tmp_path):
    store = VectorStore(tmp_path)
    chunks = [
        Chunk(str(uuid.uuid4()), "本地知识库支持严格引用", "概览", 1, "page:1", {}),
        Chunk(str(uuid.uuid4()), "unrelated english content", "Other", 2, "page:2", {}),
    ]
    store.add_document(
        "kb", "doc", "说明.pdf", chunks, [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], 3, "rev"
    )
    assert store.vector_search("kb", [1.0, 0.0, 0.0], 1)[0]["chunk_id"] == chunks[0].id
    assert store.fts_search("kb", "知识库", 1)[0]["chunk_id"] == chunks[0].id
    assert store.document_chunks("kb", "doc")[0]["document_id"] == "doc"


def test_revision_replaces_old_document_chunks(tmp_path):
    store = VectorStore(tmp_path)
    first = Chunk(str(uuid.uuid4()), "旧内容", None, None, None, {})
    second = Chunk(str(uuid.uuid4()), "新内容", None, None, None, {})
    store.add_document("kb", "doc", "doc", [first], [[1.0, 0.0]], 2, "r1")
    store.add_document("kb", "doc", "doc", [second], [[0.0, 1.0]], 2, "r2")
    hits = store.vector_search("kb", [0.0, 1.0], 10)
    assert [item["chunk_id"] for item in hits] == [second.id]
