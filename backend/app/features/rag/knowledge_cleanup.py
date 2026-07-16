from __future__ import annotations

import json
import os
from pathlib import Path

from sqlalchemy import update
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...persistence.models import KnowledgeBaseCleanup
from ...persistence.vector_store import VectorStore
from ..files.managed_storage import (
    delete_document_storage_by_id,
    delete_import_staging_by_id,
    delete_zotero_staging,
)


class KnowledgeCleanupError(RuntimeError):
    pass


def _assert_removed(paths: list[Path]) -> None:
    remaining = [str(path) for path in paths if os.path.lexists(path)]
    if remaining:
        raise KnowledgeCleanupError(
            f"知识库受管文件未能删除：{', '.join(remaining[:3])}"
        )


def cleanup_knowledge_base_storage(
    knowledge_base_id: str,
    document_ids: list[str],
    import_session_ids: list[str],
) -> None:
    settings = get_settings()
    try:
        VectorStore(settings.lance_dir).drop_knowledge_base(knowledge_base_id)
    except Exception as exc:
        raise KnowledgeCleanupError("知识库向量索引未能删除") from exc

    for import_session_id in import_session_ids:
        delete_import_staging_by_id(import_session_id)
    delete_zotero_staging(knowledge_base_id)
    for document_id in document_ids:
        delete_document_storage_by_id(knowledge_base_id, document_id)

    managed_paths = [
        *(settings.upload_dir / ".staging" / item for item in import_session_ids),
        settings.upload_dir / knowledge_base_id / "zotero-sync",
        *(settings.upload_dir / knowledge_base_id / item for item in document_ids),
        *(settings.artifact_dir / knowledge_base_id / item for item in document_ids),
    ]
    _assert_removed(managed_paths)


def new_knowledge_base_cleanup(
    knowledge_base_id: str,
    document_ids: list[str],
    import_session_ids: list[str],
) -> KnowledgeBaseCleanup:
    return KnowledgeBaseCleanup(
        knowledge_base_id=knowledge_base_id,
        payload_json=json.dumps(
            {
                "document_ids": document_ids,
                "import_session_ids": import_session_ids,
            }
        ),
    )


def requeue_knowledge_base_cleanups(session: Session) -> int:
    result = session.execute(
        update(KnowledgeBaseCleanup)
        .where(KnowledgeBaseCleanup.status.in_({"running", "failed"}))
        .values(status="queued")
    )
    return int(result.rowcount or 0)


def process_knowledge_base_cleanup(session: Session, cleanup: KnowledgeBaseCleanup) -> None:
    cleanup_id = cleanup.id
    claimed = session.execute(
        update(KnowledgeBaseCleanup)
        .where(
            KnowledgeBaseCleanup.id == cleanup_id,
            KnowledgeBaseCleanup.status == "queued",
        )
        .values(
            status="running",
            attempts=KnowledgeBaseCleanup.attempts + 1,
            error=None,
        )
    )
    session.commit()
    if claimed.rowcount != 1:
        return
    cleanup = session.get(KnowledgeBaseCleanup, cleanup_id)
    if cleanup is None:
        return
    try:
        payload = json.loads(cleanup.payload_json)
        cleanup_knowledge_base_storage(
            cleanup.knowledge_base_id,
            list(payload["document_ids"]),
            list(payload["import_session_ids"]),
        )
        session.delete(cleanup)
        session.commit()
    except Exception as exc:
        session.rollback()
        persisted = session.get(KnowledgeBaseCleanup, cleanup_id)
        if persisted is not None:
            persisted.status = "queued" if persisted.attempts < 5 else "failed"
            persisted.error = str(exc).splitlines()[-1][:500]
            session.commit()
        raise
