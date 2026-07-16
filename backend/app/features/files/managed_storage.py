from __future__ import annotations

import logging
import shutil
from pathlib import Path

from ...core.config import get_settings
from ...persistence.models import Document, DocumentImportSession, DocumentVersion

logger = logging.getLogger(__name__)
settings = get_settings()


class ManagedStorageError(ValueError):
    pass


def resolve_document_source(document: Document) -> Path:
    root = _require_managed_root(
        settings.upload_dir, document.knowledge_base_id, document.id
    )
    return _require_recorded_file(document.stored_path, root)


def resolve_version_source(document: Document, version: DocumentVersion) -> Path:
    if version.document_id != document.id:
        raise ManagedStorageError("文档版本不属于当前资料")
    root = _require_managed_root(
        settings.upload_dir,
        document.knowledge_base_id,
        document.id,
        f"v{version.version_number}",
    )
    return _require_recorded_file(version.stored_path, root)


def resolve_import_staged_file(
    import_session: DocumentImportSession, recorded_path: str | None
) -> Path:
    root = _require_managed_root(settings.upload_dir / ".staging", import_session.id)
    path = _require_recorded_file(recorded_path, root)
    if path.parent != root:
        raise ManagedStorageError("目录导入暂存路径无效")
    return path


def reset_document_upload_storage(document: Document) -> Path:
    root = _require_managed_root(
        settings.upload_dir, document.knowledge_base_id, document.id
    )
    _delete_tree(root, document.id, "stored_path")
    if root.exists():
        raise ManagedStorageError("资料存储目录无法重置")
    root.mkdir(parents=True, exist_ok=True)
    return root


def reset_zotero_staging(knowledge_base_id: str) -> Path:
    root = _require_managed_root(
        settings.upload_dir, knowledge_base_id, "zotero-sync"
    )
    _delete_tree(root, knowledge_base_id, "zotero_staging")
    if root.exists():
        raise ManagedStorageError("Zotero 暂存目录无法重置")
    root.mkdir(parents=True, exist_ok=True)
    return root


def delete_zotero_staging(knowledge_base_id: str) -> None:
    root = _managed_root(settings.upload_dir, knowledge_base_id, "zotero-sync")
    if root is not None:
        _delete_tree(root, knowledge_base_id, "zotero_staging")


def delete_document_storage(document: Document) -> None:
    roots = (
        ("stored_path", document.stored_path, settings.upload_dir),
        ("parsed_path", document.parsed_path, settings.artifact_dir),
    )
    for field, recorded_path, base in roots:
        root = _managed_root(base, document.knowledge_base_id, document.id)
        if root is None:
            continue
        _recorded_file(recorded_path, root, document.id, field)
        _delete_tree(root, document.id, field)


def delete_document_storage_by_id(
    knowledge_base_id: str, document_id: str
) -> None:
    for base in (settings.upload_dir, settings.artifact_dir):
        root = _managed_root(base, knowledge_base_id, document_id)
        if root is not None:
            _delete_tree(root, document_id, "knowledge_base_cleanup")


def delete_version_storage(document: Document, version: DocumentVersion) -> None:
    upload_root = _managed_root(
        settings.upload_dir, document.knowledge_base_id, document.id
    )
    if upload_root is not None:
        version_root = _managed_root(upload_root, f"v{version.version_number}")
        if version_root is not None:
            _recorded_file(
                version.stored_path,
                version_root,
                document.id,
                "version.stored_path",
            )
            _delete_tree(version_root, document.id, "version.stored_path")

    artifact_root = _managed_root(
        settings.artifact_dir, document.knowledge_base_id, document.id
    )
    if artifact_root is None:
        return
    parsed = _recorded_file(
        version.parsed_path, artifact_root, document.id, "version.parsed_path"
    )
    expected = artifact_root / f"{version.id}.json"
    if parsed is not None and parsed != expected:
        logger.warning(
            "Ignoring persisted path for a different managed artifact",
            extra={"entity_id": document.id, "field": "version.parsed_path"},
        )
    _delete_file(expected, artifact_root, document.id, "version.parsed_path")


def delete_import_staged_file(
    import_session: DocumentImportSession, recorded_path: str | None
) -> None:
    root = _managed_root(settings.upload_dir / ".staging", import_session.id)
    if root is None:
        return
    path = _recorded_file(recorded_path, root, import_session.id, "staged_path")
    if path is not None and path.parent == root:
        _delete_file(path, root, import_session.id, "staged_path")


def delete_import_staging(import_session: DocumentImportSession) -> None:
    delete_import_staging_by_id(import_session.id)


def delete_import_staging_by_id(import_session_id: str) -> None:
    root = _managed_root(settings.upload_dir / ".staging", import_session_id)
    if root is not None:
        _delete_tree(root, import_session_id, "staged_path")


def _managed_root(base: Path, *segments: str) -> Path | None:
    resolved_base = base.resolve()
    candidate = resolved_base.joinpath(*segments)
    try:
        resolved_candidate = candidate.resolve()
    except (OSError, RuntimeError):
        resolved_candidate = None
    if (
        resolved_candidate is None
        or resolved_candidate == resolved_base
        or not resolved_candidate.is_relative_to(resolved_base)
        or resolved_candidate != candidate
    ):
        logger.error("Refusing to access storage outside its managed root")
        return None
    return candidate


def _require_managed_root(base: Path, *segments: str) -> Path:
    root = _managed_root(base, *segments)
    if root is None:
        raise ManagedStorageError("受管存储目录无效")
    return root


def _require_recorded_file(recorded_path: str | None, root: Path) -> Path:
    if not recorded_path:
        raise ManagedStorageError("受管文件路径为空")
    path = Path(recorded_path)
    try:
        resolved_path = path.resolve()
    except (OSError, RuntimeError) as exc:
        raise ManagedStorageError("受管文件路径无效") from exc
    if resolved_path == root or not resolved_path.is_relative_to(root):
        raise ManagedStorageError("受管文件路径超出资料目录")
    return path


def _recorded_file(
    recorded_path: str | None, root: Path, entity_id: str, field: str
) -> Path | None:
    if not recorded_path:
        return None
    path = Path(recorded_path)
    try:
        resolved_path = path.resolve()
    except (OSError, RuntimeError):
        resolved_path = None
    if (
        resolved_path is None
        or resolved_path == root
        or not resolved_path.is_relative_to(root)
    ):
        logger.warning(
            "Ignoring persisted path outside its managed storage root",
            extra={"entity_id": entity_id, "field": field},
        )
        return None
    return path


def _delete_file(path: Path, root: Path, entity_id: str, field: str) -> None:
    checked = _recorded_file(str(path), root, entity_id, field)
    if checked is None or not checked.exists():
        return
    if not checked.is_file():
        logger.error(
            "Refusing to remove a non-file managed storage entry",
            extra={"entity_id": entity_id, "field": field},
        )
        return
    try:
        checked.unlink()
    except OSError:
        logger.exception(
            "Failed to remove managed storage file",
            extra={"entity_id": entity_id, "field": field},
        )


def _delete_tree(root: Path, entity_id: str, field: str) -> None:
    try:
        resolved_root = root.resolve()
    except (OSError, RuntimeError):
        resolved_root = None
    if resolved_root != root:
        logger.error(
            "Refusing to remove a redirected managed storage root",
            extra={"entity_id": entity_id, "field": field},
        )
        return
    if not root.exists():
        return
    if not root.is_dir():
        logger.error(
            "Refusing to remove a non-directory managed storage root",
            extra={"entity_id": entity_id, "field": field},
        )
        return
    try:
        shutil.rmtree(root)
    except OSError:
        logger.exception(
            "Failed to remove managed storage directory",
            extra={"entity_id": entity_id, "field": field},
        )
