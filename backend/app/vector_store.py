from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jieba
import lancedb
import pyarrow as pa
from lancedb.index import FTS

from .chunking import Chunk


class VectorStore:
    def __init__(self, path: Path):
        self.db = lancedb.connect(path.as_posix())

    @staticmethod
    def table_name(knowledge_base_id: str) -> str:
        return "kb_" + knowledge_base_id.replace("-", "_")

    def has_table(self, knowledge_base_id: str) -> bool:
        return self.table_name(knowledge_base_id) in self.db.list_tables().tables

    def add_document(
        self,
        knowledge_base_id: str,
        document_id: str,
        document_name: str,
        chunks: list[Chunk],
        vectors: list[list[float]],
        dimensions: int,
        revision: str,
    ) -> None:
        if len(chunks) != len(vectors):
            raise ValueError("文本块与向量数量不一致")
        rows = [
            {
                "chunk_id": chunk.id,
                "document_id": document_id,
                "document_name": document_name,
                "text": chunk.text,
                "fts_text": " ".join(jieba.cut(chunk.text, cut_all=False)),
                "vector": vector,
                "section": chunk.section or "",
                "page": chunk.page,
                "locator": chunk.locator or "",
                "metadata_json": json.dumps(chunk.metadata, ensure_ascii=False),
                "revision": revision,
            }
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        schema = pa.schema(
            [
                pa.field("chunk_id", pa.string()),
                pa.field("document_id", pa.string()),
                pa.field("document_name", pa.string()),
                pa.field("text", pa.string()),
                pa.field("fts_text", pa.string()),
                pa.field("vector", pa.list_(pa.float32(), dimensions)),
                pa.field("section", pa.string()),
                pa.field("page", pa.int32()),
                pa.field("locator", pa.string()),
                pa.field("metadata_json", pa.string()),
                pa.field("revision", pa.string()),
            ]
        )
        table_name = self.table_name(knowledge_base_id)
        arrow = pa.Table.from_pylist(rows, schema=schema)
        if table_name in self.db.list_tables().tables:
            table = self.db.open_table(table_name)
            table.add(arrow)
        else:
            table = self.db.create_table(table_name, data=arrow)
        table.create_index(
            "fts_text",
            replace=True,
            config=FTS(base_tokenizer="whitespace", lower_case=True, with_position=True),
        )
        table.delete(f"document_id = '{document_id}' AND revision != '{revision}'")

    def delete_document(self, knowledge_base_id: str, document_id: str) -> None:
        if not self.has_table(knowledge_base_id):
            return
        table = self.db.open_table(self.table_name(knowledge_base_id))
        table.delete(f"document_id = '{document_id}'")

    def drop_knowledge_base(self, knowledge_base_id: str) -> None:
        name = self.table_name(knowledge_base_id)
        if name in self.db.list_tables().tables:
            self.db.drop_table(name)

    def vector_search(
        self, knowledge_base_id: str, query_vector: list[float], limit: int = 40
    ) -> list[dict[str, Any]]:
        if not self.has_table(knowledge_base_id):
            return []
        table = self.db.open_table(self.table_name(knowledge_base_id))
        return (
            table.search(query_vector, vector_column_name="vector")
            .limit(limit)
            .select(
                [
                    "chunk_id",
                    "document_id",
                    "document_name",
                    "text",
                    "section",
                    "page",
                    "locator",
                    "_distance",
                ]
            )
            .to_list()
        )

    def fts_search(
        self, knowledge_base_id: str, query: str, limit: int = 40
    ) -> list[dict[str, Any]]:
        if not self.has_table(knowledge_base_id):
            return []
        table = self.db.open_table(self.table_name(knowledge_base_id))
        return (
            table.search(
                " ".join(jieba.cut(query, cut_all=False)),
                query_type="fts",
                fts_columns="fts_text",
            )
            .limit(limit)
            .select(
                [
                    "chunk_id",
                    "document_id",
                    "document_name",
                    "text",
                    "section",
                    "page",
                    "locator",
                    "_score",
                ]
            )
            .to_list()
        )

    def document_chunks(self, knowledge_base_id: str, document_id: str) -> list[dict[str, Any]]:
        if not self.has_table(knowledge_base_id):
            return []
        table = self.db.open_table(self.table_name(knowledge_base_id))
        safe_id = document_id.replace("'", "''")
        return (
            table.search()
            .where(f"document_id = '{safe_id}'", prefilter=True)
            .select(
                ["chunk_id", "document_id", "document_name", "text", "section", "page", "locator"]
            )
            .limit(10000)
            .to_list()
        )

    def optimize(self, knowledge_base_id: str) -> None:
        if self.has_table(knowledge_base_id):
            self.db.open_table(self.table_name(knowledge_base_id)).optimize()
