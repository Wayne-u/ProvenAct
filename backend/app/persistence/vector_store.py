from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jieba
import lancedb
import pyarrow as pa
from lancedb.index import FTS

from ..core.config import get_settings
from ..ingestion.chunking import ChildChunk, ParentChunk

_jieba_cache_dir = get_settings().rag_jieba_cache_dir
_jieba_cache_dir.mkdir(parents=True, exist_ok=True)
jieba.dt.tmp_dir = str(_jieba_cache_dir)


class VectorStore:
    def __init__(self, path: Path):
        self.db = lancedb.connect(path.as_posix())

    @staticmethod
    def _base(knowledge_base_id: str) -> str:
        return "kb_" + knowledge_base_id.replace("-", "_")

    def child_table_name(self, knowledge_base_id: str) -> str:
        return self._base(knowledge_base_id) + "_children"

    def parent_table_name(self, knowledge_base_id: str) -> str:
        return self._base(knowledge_base_id) + "_parents"

    def migrate_table_names(self) -> None:
        suffix = "_" + "v" + str(2)
        tables = set(self.db.list_tables().tables)
        for old_name in list(tables):
            if old_name.endswith("_children" + suffix):
                new_name = old_name.removesuffix(suffix)
            elif old_name.endswith("_parents" + suffix):
                new_name = old_name.removesuffix(suffix)
            else:
                continue
            old_table = self.db.open_table(old_name)
            old_rows = old_table.count_rows()
            if new_name not in tables:
                self.db.create_table(new_name, data=old_table.to_arrow())
            if self.db.open_table(new_name).count_rows() != old_rows:
                raise RuntimeError(f"索引表迁移校验失败: {old_name}")
            self.db.drop_table(old_name)
            tables.discard(old_name)
            tables.add(new_name)

    def has_table(self, knowledge_base_id: str) -> bool:
        return self.child_table_name(knowledge_base_id) in self.db.list_tables().tables

    @staticmethod
    def _safe(value: str) -> str:
        return value.replace("'", "''")

    def _document_filter(self, document_ids: list[str] | None) -> str | None:
        if document_ids is None:
            return None
        if not document_ids:
            return "document_id = '__none__'"
        values = ",".join(f"'{self._safe(value)}'" for value in document_ids)
        return f"document_id IN ({values})"

    def add_document(
        self,
        knowledge_base_id: str,
        document_id: str,
        document_name: str,
        parents: list[ParentChunk],
        children: list[ChildChunk],
        vectors: list[list[float]],
        dimensions: int,
        revision: str,
        refresh_fts: bool = True,
    ) -> None:
        if len(children) != len(vectors):
            raise ValueError("Child 与向量数量不一致")
        child_rows = [
            {
                "chunk_id": child.id,
                "parent_id": child.parent_id,
                "document_id": document_id,
                "document_name": document_name,
                "text": child.text,
                "embedding_text": child.embedding_text,
                "fts_text": " ".join(jieba.cut(child.embedding_text, cut_all=False)),
                "heading_path": child.heading_path,
                "content_kind": child.content_kind,
                "page_start": child.page_start,
                "page_end": child.page_end,
                "line_start": child.line_start,
                "line_end": child.line_end,
                "locator": child.locator,
                "metadata_json": json.dumps(child.metadata, ensure_ascii=False),
                "revision": revision,
                "vector": vector,
            }
            for child, vector in zip(children, vectors, strict=True)
        ]
        parent_rows = [
            {
                "parent_id": parent.id,
                "document_id": document_id,
                "document_name": document_name,
                "text": parent.text,
                "heading_path": parent.heading_path,
                "content_kind": parent.content_kind,
                "page_start": parent.page_start,
                "page_end": parent.page_end,
                "line_start": parent.line_start,
                "line_end": parent.line_end,
                "locator": parent.locator,
                "metadata_json": json.dumps(parent.metadata, ensure_ascii=False),
                "revision": revision,
            }
            for parent in parents
        ]
        child_schema = pa.schema(
            [
                pa.field("chunk_id", pa.string()),
                pa.field("parent_id", pa.string()),
                pa.field("document_id", pa.string()),
                pa.field("document_name", pa.string()),
                pa.field("text", pa.string()),
                pa.field("embedding_text", pa.string()),
                pa.field("fts_text", pa.string()),
                pa.field("heading_path", pa.string()),
                pa.field("content_kind", pa.string()),
                pa.field("page_start", pa.int32()),
                pa.field("page_end", pa.int32()),
                pa.field("line_start", pa.int32()),
                pa.field("line_end", pa.int32()),
                pa.field("locator", pa.string()),
                pa.field("metadata_json", pa.string()),
                pa.field("revision", pa.string()),
                pa.field("vector", pa.list_(pa.float32(), dimensions)),
            ]
        )
        parent_schema = pa.schema(
            [
                pa.field("parent_id", pa.string()),
                pa.field("document_id", pa.string()),
                pa.field("document_name", pa.string()),
                pa.field("text", pa.string()),
                pa.field("heading_path", pa.string()),
                pa.field("content_kind", pa.string()),
                pa.field("page_start", pa.int32()),
                pa.field("page_end", pa.int32()),
                pa.field("line_start", pa.int32()),
                pa.field("line_end", pa.int32()),
                pa.field("locator", pa.string()),
                pa.field("metadata_json", pa.string()),
                pa.field("revision", pa.string()),
            ]
        )
        self._replace_document_rows(
            self.child_table_name(knowledge_base_id), child_rows, child_schema, document_id
        )
        self._replace_document_rows(
            self.parent_table_name(knowledge_base_id), parent_rows, parent_schema, document_id
        )
        if refresh_fts:
            self.refresh_fts_index(knowledge_base_id)

    def refresh_fts_index(self, knowledge_base_id: str) -> None:
        name = self.child_table_name(knowledge_base_id)
        if name not in self.db.list_tables().tables:
            return
        self.db.open_table(name).create_index(
            "fts_text",
            replace=True,
            config=FTS(base_tokenizer="whitespace", lower_case=True, with_position=True),
        )

    def _replace_document_rows(
        self, table_name: str, rows: list[dict[str, Any]], schema: pa.Schema, document_id: str
    ) -> None:
        arrow = pa.Table.from_pylist(rows, schema=schema)
        if table_name in self.db.list_tables().tables:
            table = self.db.open_table(table_name)
            table.delete(f"document_id = '{self._safe(document_id)}'")
            if rows:
                table.add(arrow)
        else:
            self.db.create_table(table_name, data=arrow)

    def delete_document(self, knowledge_base_id: str, document_id: str) -> None:
        for name in (
            self.child_table_name(knowledge_base_id),
            self.parent_table_name(knowledge_base_id),
        ):
            if name in self.db.list_tables().tables:
                self.db.open_table(name).delete(f"document_id = '{self._safe(document_id)}'")

    def drop_knowledge_base(self, knowledge_base_id: str) -> None:
        tables = self.db.list_tables().tables
        for name in (
            self.child_table_name(knowledge_base_id),
            self.parent_table_name(knowledge_base_id),
        ):
            if name in tables:
                self.db.drop_table(name)

    @staticmethod
    def _columns() -> list[str]:
        return [
            "chunk_id",
            "parent_id",
            "document_id",
            "document_name",
            "text",
            "heading_path",
            "content_kind",
            "page_start",
            "page_end",
            "line_start",
            "line_end",
            "locator",
        ]

    def vector_search(
        self,
        knowledge_base_id: str,
        query_vector: list[float],
        limit: int = 30,
        document_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        if not self.has_table(knowledge_base_id):
            return []
        query = self.db.open_table(self.child_table_name(knowledge_base_id)).search(
            query_vector, vector_column_name="vector"
        )
        if where := self._document_filter(document_ids):
            query = query.where(where, prefilter=True)
        return query.limit(limit).select(self._columns() + ["_distance"]).to_list()

    def fts_search(
        self,
        knowledge_base_id: str,
        query_text: str,
        limit: int = 30,
        document_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        if not self.has_table(knowledge_base_id):
            return []
        query = self.db.open_table(self.child_table_name(knowledge_base_id)).search(
            " ".join(jieba.cut(query_text, cut_all=False)),
            query_type="fts",
            fts_columns="fts_text",
        )
        if where := self._document_filter(document_ids):
            query = query.where(where, prefilter=True)
        return query.limit(limit).select(self._columns() + ["_score"]).to_list()

    def parents(self, knowledge_base_id: str, parent_ids: list[str]) -> dict[str, dict[str, Any]]:
        name = self.parent_table_name(knowledge_base_id)
        if not parent_ids or name not in self.db.list_tables().tables:
            return {}
        values = ",".join(f"'{self._safe(value)}'" for value in parent_ids)
        rows = self.db.open_table(name).search().where(f"parent_id IN ({values})").to_list()
        return {row["parent_id"]: row for row in rows}

    def document_chunks(self, knowledge_base_id: str, document_id: str) -> list[dict[str, Any]]:
        if not self.has_table(knowledge_base_id):
            return []
        return (
            self.db.open_table(self.child_table_name(knowledge_base_id))
            .search()
            .where(f"document_id = '{self._safe(document_id)}'", prefilter=True)
            .select(self._columns())
            .limit(10000)
            .to_list()
        )

    def optimize(self, knowledge_base_id: str) -> None:
        for name in (
            self.child_table_name(knowledge_base_id),
            self.parent_table_name(knowledge_base_id),
        ):
            if name in self.db.list_tables().tables:
                self.db.open_table(name).optimize()
