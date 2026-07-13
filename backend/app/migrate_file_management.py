from __future__ import annotations

import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

from sqlalchemy import select

from .config import get_settings
from .database import SessionLocal, init_database
from .models import (
    Document,
    DocumentFolder,
    DocumentTag,
    DocumentTagAssignment,
    DocumentVersion,
)
from .vector_store import VectorStore


def _folder_depth(folder: DocumentFolder, folders: dict[str, DocumentFolder]) -> int:
    depth = 0
    parent_id = folder.parent_id
    seen: set[str] = set()
    while parent_id and parent_id not in seen:
        seen.add(parent_id)
        depth += 1
        parent_id = folders.get(parent_id).parent_id if parent_id in folders else None
    return depth


def _tag_for_folder(session, folder: DocumentFolder) -> DocumentTag:
    tag = session.scalar(
        select(DocumentTag).where(
            DocumentTag.knowledge_base_id == folder.knowledge_base_id,
            DocumentTag.name == folder.name,
        )
    )
    if tag:
        return tag
    tag = DocumentTag(knowledge_base_id=folder.knowledge_base_id, name=folder.name)
    session.add(tag)
    session.flush()
    return tag


def _read_legacy_memberships(path: Path) -> list[tuple[str, str]]:
    connection = sqlite3.connect(path)
    try:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'document_folder_memberships'"
        ).fetchone()
        if not exists:
            return []
        return list(
            connection.execute(
                "SELECT document_id, folder_id FROM document_folder_memberships"
            )
        )
    finally:
        connection.close()


def _migrate_documents(legacy_memberships: list[tuple[str, str]]) -> None:
    with SessionLocal() as session:
        folders = {folder.id: folder for folder in session.scalars(select(DocumentFolder))}
        memberships: dict[str, list[DocumentFolder]] = defaultdict(list)
        for document_id, folder_id in legacy_memberships:
            folder = folders.get(folder_id)
            if folder:
                memberships[document_id].append(folder)

        for document in session.scalars(select(Document)):
            candidates = memberships.get(document.id, [])
            if candidates:
                manual = [folder for folder in candidates if folder.source_kind == "manual"]
                ranked = manual or candidates
                ranked.sort(key=lambda item: (_folder_depth(item, folders), item.created_at), reverse=True)
                document.primary_folder_id = ranked[0].id
            if document.primary_folder_id:
                for folder in candidates:
                    if folder.id == document.primary_folder_id or folder.is_system:
                        continue
                    tag = _tag_for_folder(session, folder)
                    exists = session.scalar(
                        select(DocumentTagAssignment.id).where(
                            DocumentTagAssignment.document_id == document.id,
                            DocumentTagAssignment.tag_id == tag.id,
                        )
                    )
                    if not exists:
                        session.add(DocumentTagAssignment(document_id=document.id, tag_id=tag.id))
            version = session.scalar(
                select(DocumentVersion.id).where(DocumentVersion.document_id == document.id)
            )
            if not version:
                path = Path(document.stored_path)
                session.add(
                    DocumentVersion(
                        document_id=document.id,
                        version_number=1,
                        is_active=True,
                        sha256=document.sha256,
                        size_bytes=path.stat().st_size if path.is_file() else 0,
                        mime_type=document.mime_type,
                        stored_path=document.stored_path,
                        parsed_path=document.parsed_path,
                        status=document.status,
                        error_message=document.error,
                        chunk_count=document.chunk_count,
                        index_revision=document.index_revision,
                    )
                )
        session.commit()


def _replace_json_folder_id(session, old_id: str, new_id: str) -> None:
    tables = (
        ("conversations", "active_retrieval_folder_ids_json"),
        ("messages", "retrieval_folder_ids_json"),
        ("agent_tasks", "retrieval_folder_ids_json"),
        ("evaluation_cases", "retrieval_folder_ids_json"),
    )
    for table, column in tables:
        rows = session.connection().exec_driver_sql(
            f"SELECT id, {column} FROM {table} WHERE {column} LIKE ?", (f"%{old_id}%",)
        )
        for row_id, raw in rows:
            values = [new_id if value == old_id else value for value in json.loads(raw or "[]")]
            values = list(dict.fromkeys(values))
            session.connection().exec_driver_sql(
                f"UPDATE {table} SET {column} = ? WHERE id = ?", (json.dumps(values), row_id)
            )


def _merge_folder(session, source: DocumentFolder, target: DocumentFolder) -> None:
    source_children = list(
        session.scalars(select(DocumentFolder).where(DocumentFolder.parent_id == source.id))
    )
    for child in source_children:
        collision = session.scalar(
            select(DocumentFolder).where(
                DocumentFolder.parent_id == target.id,
                DocumentFolder.name == child.name,
                DocumentFolder.id != child.id,
            )
        )
        if collision:
            _merge_folder(session, child, collision)
        else:
            child.parent_id = target.id
    for document in session.scalars(
        select(Document).where(Document.primary_folder_id == source.id)
    ):
        document.primary_folder_id = target.id
    session.connection().exec_driver_sql(
        "UPDATE document_import_sources SET folder_id = ? WHERE folder_id = ?",
        (target.id, source.id),
    )
    _replace_json_folder_id(session, source.id, target.id)
    session.delete(source)
    session.flush()


def _collapse_duplicate_folders() -> None:
    with SessionLocal() as session:
        changed = True
        while changed:
            changed = False
            folders = list(session.scalars(select(DocumentFolder)))
            by_id = {folder.id: folder for folder in folders}
            for folder in folders:
                parent = by_id.get(folder.parent_id or "")
                if parent and folder.name == parent.name and not folder.is_system:
                    _merge_folder(session, folder, parent)
                    changed = True
                    break
        session.commit()


def _remove_sha_unique_constraint(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        indexes = connection.execute("PRAGMA index_list('documents')").fetchall()
        unique_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'documents'"
        ).fetchone()[0]
        if "uq_kb_sha256" not in unique_sql and not any(
            row[2] and row[3] == "u" for row in indexes
        ):
            return
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.executescript(
            """
            CREATE TABLE documents_new (
                id VARCHAR(36) NOT NULL PRIMARY KEY,
                knowledge_base_id VARCHAR(36) NOT NULL REFERENCES knowledge_bases(id),
                primary_folder_id VARCHAR(36) REFERENCES document_folders(id),
                import_source_id VARCHAR(36) REFERENCES document_import_sources(id),
                source_relative_path TEXT,
                name VARCHAR(500) NOT NULL,
                source_type VARCHAR(32) NOT NULL,
                source_uri TEXT,
                stored_path TEXT NOT NULL,
                parsed_path TEXT,
                sha256 VARCHAR(64) NOT NULL,
                mime_type VARCHAR(150),
                status VARCHAR(24) NOT NULL,
                error TEXT,
                chunk_count INTEGER NOT NULL,
                index_revision VARCHAR(36),
                deleted_at DATETIME,
                purge_after DATETIME,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            INSERT INTO documents_new SELECT
                id, knowledge_base_id, primary_folder_id, import_source_id,
                source_relative_path, name, source_type, source_uri, stored_path,
                parsed_path, sha256, mime_type, status, error, chunk_count,
                index_revision, deleted_at, purge_after, created_at, updated_at
            FROM documents;
            DROP TABLE documents;
            ALTER TABLE documents_new RENAME TO documents;
            CREATE INDEX ix_documents_knowledge_base_id ON documents (knowledge_base_id);
            CREATE INDEX ix_documents_primary_folder_id ON documents (primary_folder_id);
            CREATE INDEX ix_documents_import_source_id ON documents (import_source_id);
            CREATE INDEX ix_documents_status ON documents (status);
            CREATE INDEX ix_documents_deleted_at ON documents (deleted_at);
            CREATE INDEX ix_documents_purge_after ON documents (purge_after);
            """
        )
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(f"数据库外键校验失败: {violations[:5]}")
        connection.commit()
    finally:
        connection.close()


def _remove_orphan_records() -> None:
    with SessionLocal() as session:
        orphan_ids = [
            row[0]
            for row in session.connection().exec_driver_sql(
                "SELECT agent_tasks.id FROM agent_tasks "
                "LEFT JOIN knowledge_bases ON knowledge_bases.id = agent_tasks.knowledge_base_id "
                "WHERE knowledge_bases.id IS NULL"
            )
        ]
        if orphan_ids:
            placeholders = ",".join("?" for _ in orphan_ids)
            session.connection().exec_driver_sql(
                f"DELETE FROM agent_events WHERE task_id IN ({placeholders})", tuple(orphan_ids)
            )
            session.connection().exec_driver_sql(
                f"DELETE FROM agent_tool_executions WHERE task_id IN ({placeholders})",
                tuple(orphan_ids),
            )
            session.connection().exec_driver_sql(
                f"DELETE FROM agent_research_subtasks WHERE task_id IN ({placeholders})",
                tuple(orphan_ids),
            )
            session.connection().exec_driver_sql(
                f"DELETE FROM agent_tasks WHERE id IN ({placeholders})", tuple(orphan_ids)
            )
        session.commit()


def migrate() -> None:
    settings = get_settings()
    database_path = settings.data_dir / "metadata.db"
    memberships = _read_legacy_memberships(database_path)
    init_database()
    _remove_orphan_records()
    _migrate_documents(memberships)
    _collapse_duplicate_folders()
    _remove_sha_unique_constraint(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute("DROP TABLE IF EXISTS document_folder_memberships")
    VectorStore(settings.lance_dir).migrate_table_names()
    print("File management migration complete", flush=True)


if __name__ == "__main__":
    try:
        migrate()
    except Exception as exc:
        print(f"File management migration failed: {exc}", file=sys.stderr)
        raise
