from __future__ import annotations

from pathlib import Path, PurePosixPath

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ...persistence.models import (
    Document,
    DocumentFolder,
    IngestionJob,
    KnowledgeBase,
)
from ..files.service import (
    create_version_job,
    default_folder,
    ensure_relative_folder,
    safe_relative_path,
)


def create_document_job(
    session: Session,
    kb: KnowledgeBase,
    name: str,
    source_type: str,
    source_uri: str | None,
    path: Path,
    sha256: str,
    mime_type: str | None,
    folder_ids: list[str],
) -> tuple[Document, IngestionJob | None]:
    document = Document(
        knowledge_base_id=kb.id,
        primary_folder_id=folder_ids[0] if folder_ids else None,
        name=name,
        source_type=source_type,
        source_uri=source_uri,
        stored_path="",
        sha256=sha256,
        mime_type=mime_type,
    )
    session.add(document)
    session.flush()
    job = create_version_job(
        session,
        document,
        path,
        sha256,
        path.stat().st_size,
        mime_type,
        file_name=name,
    )
    session.commit()
    return document, job


def upload_target_folder(
    session: Session,
    kb_id: str,
    folder_id: str | None,
    relative_path: str | None,
) -> DocumentFolder:
    base = session.get(DocumentFolder, folder_id) if folder_id else default_folder(session, kb_id)
    if not base or base.knowledge_base_id != kb_id:
        raise HTTPException(422, "目标文件夹不属于当前知识库")
    if not relative_path:
        return base
    return ensure_relative_folder(
        session,
        kb_id,
        base.id,
        parse_upload_relative_path(relative_path),
    )


def parse_upload_relative_path(value: str) -> PurePosixPath:
    try:
        return safe_relative_path(value)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
