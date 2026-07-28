import jieba

from app.core.config import get_settings
from app.ingestion.chunking import ParsedBlock, build_chunk_tree
from app.persistence.vector_store import VectorStore


def test_jieba_cache_stays_in_project_model_cache():
    assert jieba.dt.tmp_dir == str(get_settings().rag_jieba_cache_dir)


def test_vector_and_chinese_fts_search(tmp_path):
    store = VectorStore(tmp_path)
    tree = build_chunk_tree(
        "doc",
        "说明.pdf",
        [
            ParsedBlock("本地知识库支持严格引用", section="概览", page=1),
            ParsedBlock("unrelated english content", section="Other", page=2),
        ],
    )
    store.add_document(
        "kb",
        "doc",
        "说明.pdf",
        tree.parents,
        tree.children,
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        3,
        "rev",
    )
    assert store.vector_search("kb", [1.0, 0.0, 0.0], 1)[0]["chunk_id"] == tree.children[0].id
    assert store.fts_search("kb", "知识库", 1)[0]["chunk_id"] == tree.children[0].id
    assert store.document_chunks("kb", "doc")[0]["document_id"] == "doc"


def test_revision_replaces_old_document_chunks(tmp_path):
    store = VectorStore(tmp_path)
    first = build_chunk_tree("doc", "doc", [ParsedBlock("旧内容")])
    second = build_chunk_tree("doc", "doc", [ParsedBlock("新内容")])
    store.add_document("kb", "doc", "doc", first.parents, first.children, [[1.0, 0.0]], 2, "r1")
    store.add_document("kb", "doc", "doc", second.parents, second.children, [[0.0, 1.0]], 2, "r2")
    hits = store.vector_search("kb", [0.0, 1.0], 10)
    assert [item["chunk_id"] for item in hits] == [second.children[0].id]
