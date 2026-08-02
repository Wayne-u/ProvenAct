from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from fastapi import UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.features.chat.followups.models import ConversationFollowUp, FollowUpAttachment
from app.persistence.models import Message, MessageAttachment

MAX_ATTACHMENTS = 10
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_PROMPT_IMAGES = 10
_SAFE_RUN_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


@dataclass(frozen=True)
class StagedAttachment:
    ordinal: int
    display_name: str
    mime_type: str
    size_bytes: int
    sha256: str
    path: Path
    is_image: bool


class StoredAttachment(Protocol):
    id: str
    ordinal: int
    display_name: str
    mime_type: str
    size_bytes: int
    sha256: str
    storage_key: str
    is_image: bool


def safe_display_name(value: str) -> str:
    name = Path(value or "file").name.strip()
    cleaned = re.sub(r"[^\w.()\- \u4e00-\u9fff]+", "_", name).strip(" .")
    return (cleaned or "file")[:255]


def _image_mime(header: bytes) -> str | None:
    for signature, mime_type in IMAGE_SIGNATURES:
        if header.startswith(signature):
            return mime_type
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    return None


async def stage_attachments(
    files: list[UploadFile],
    ordinals: list[int],
) -> list[StagedAttachment]:
    if len(files) > MAX_ATTACHMENTS:
        raise ValueError(f"每条消息最多添加 {MAX_ATTACHMENTS} 个附件")
    if len(files) != len(ordinals):
        raise ValueError("附件序号与文件数量不一致")
    if any(value < 1 for value in ordinals) or len(set(ordinals)) != len(ordinals):
        raise ValueError("附件序号必须为不重复的正整数")
    settings = get_settings()
    staging_root = settings.chat_attachment_dir / ".staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    max_total = settings.upload_max_mb * 1024 * 1024
    staged: list[StagedAttachment] = []
    total = 0
    temporary: Path | None = None
    try:
        for upload, ordinal in zip(files, ordinals, strict=True):
            display_name = safe_display_name(upload.filename or "file")
            temporary = staging_root / uuid.uuid4().hex
            digest = hashlib.sha256()
            size = 0
            header = b""
            with temporary.open("xb") as target:
                while chunk := await upload.read(1024 * 1024):
                    if len(header) < 16:
                        header += chunk[: 16 - len(header)]
                    size += len(chunk)
                    total += len(chunk)
                    if total > max_total:
                        raise ValueError(
                            f"单条消息的附件总大小不能超过 {settings.upload_max_mb} MB"
                        )
                    digest.update(chunk)
                    target.write(chunk)
            await upload.close()
            image_mime = _image_mime(header)
            if image_mime and size > MAX_IMAGE_BYTES:
                raise ValueError("可直接识别的单张图片不能超过 10 MB")
            mime_type = (
                image_mime
                or upload.content_type
                or (mimetypes.guess_type(display_name)[0] or "application/octet-stream")
            )
            staged.append(
                StagedAttachment(
                    ordinal=ordinal,
                    display_name=display_name,
                    mime_type=mime_type,
                    size_bytes=size,
                    sha256=digest.hexdigest(),
                    path=temporary,
                    is_image=image_mime is not None,
                )
            )
            temporary = None
    except Exception:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        for item in staged:
            item.path.unlink(missing_ok=True)
        for upload in files[len(staged) :]:
            await upload.close()
        raise
    return staged


def discard_staged(staged: list[StagedAttachment]) -> None:
    for item in staged:
        item.path.unlink(missing_ok=True)


def persist_staged(
    session: Session,
    message_id: str,
    staged: list[StagedAttachment],
) -> list[MessageAttachment]:
    store_staged(staged)
    attachments: list[MessageAttachment] = []
    for item in staged:
        attachment = MessageAttachment(
            message_id=message_id,
            ordinal=item.ordinal,
            display_name=item.display_name,
            mime_type=item.mime_type,
            size_bytes=item.size_bytes,
            sha256=item.sha256,
            storage_key=item.sha256,
            is_image=item.is_image,
        )
        session.add(attachment)
        attachments.append(attachment)
    session.flush()
    return attachments


def store_staged(staged: list[StagedAttachment]) -> None:
    root = get_settings().chat_attachment_dir
    for item in staged:
        target = root / item.sha256
        if target.exists():
            item.path.unlink(missing_ok=True)
        else:
            item.path.replace(target)


def clone_attachments(
    session: Session,
    source_message_id: str,
    target_message_id: str,
) -> list[MessageAttachment]:
    return clone_stored_attachments(
        session,
        message_attachments(session, source_message_id),
        target_message_id,
    )


def clone_stored_attachments(
    session: Session,
    source: list[StoredAttachment],
    target_message_id: str,
) -> list[MessageAttachment]:
    copies = []
    for item in source:
        copied = MessageAttachment(
            message_id=target_message_id,
            ordinal=item.ordinal,
            display_name=item.display_name,
            mime_type=item.mime_type,
            size_bytes=item.size_bytes,
            sha256=item.sha256,
            storage_key=item.storage_key,
            is_image=item.is_image,
        )
        session.add(copied)
        copies.append(copied)
    session.flush()
    return copies


def attachment_path(attachment: StoredAttachment) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", attachment.storage_key):
        raise RuntimeError("附件存储键无效")
    path = get_settings().chat_attachment_dir / attachment.storage_key
    if not path.is_file():
        raise RuntimeError("附件文件不存在")
    return path


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def attachment_input_path(run_id: str, attachment: StoredAttachment) -> Path:
    if not _SAFE_RUN_ID.fullmatch(run_id):
        raise RuntimeError("当前运行标识无效")
    source = attachment_path(attachment)
    target = (
        get_settings().run_artifact_dir
        / run_id
        / "inputs"
        / "attachments"
        / f"{attachment.id}-{attachment.display_name}"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file():
        if _sha256(target) != attachment.sha256:
            raise RuntimeError("运行附件副本校验失败")
        return target.resolve()
    temporary = target.with_name(f"{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        shutil.copyfile(source, temporary)
        if _sha256(temporary) != attachment.sha256:
            raise RuntimeError("运行附件副本校验失败")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target.resolve()


def prompt_text(
    content: str,
    attachments: list[StoredAttachment],
    *,
    run_id: str,
) -> str:
    text = content.strip()
    if not attachments:
        return text
    lines = [
        "附件清单（path 是当前任务可访问的只读实际文件路径；UTF-8 文本可用 read_file，"
        "其他格式由匹配的 Skill 通过 Shell 处理）："
    ]
    for item in sorted(attachments, key=lambda value: value.ordinal):
        label = "Image" if item.is_image else "File"
        lines.append(
            f"- [{label} #{item.ordinal}] {item.display_name}；"
            f"MIME={item.mime_type}；bytes={item.size_bytes}；"
            f'path="{attachment_input_path(run_id, item)}"'
        )
    return "\n\n".join(filter(None, (text, "\n".join(lines))))


def prompt_content(
    content: str,
    attachments: list[StoredAttachment],
    *,
    run_id: str,
    supports_vision: bool,
) -> str | list[dict[str, object]]:
    text = prompt_text(content, attachments, run_id=run_id)
    images = [item for item in attachments if item.is_image]
    if not supports_vision or not images:
        return text
    blocks: list[dict[str, object]] = [{"type": "text", "text": text}]
    for item in images:
        encoded = base64.b64encode(attachment_path(item).read_bytes()).decode("ascii")
        blocks.append(
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:{item.mime_type};base64,{encoded}",
                    "detail": "auto",
                },
            }
        )
    return blocks


def image_block_count(content: object) -> int:
    if not isinstance(content, list):
        return 0
    return sum(
        1 for block in content if isinstance(block, dict) and block.get("type") == "image_url"
    )


def limit_history_images(
    messages: list[dict[str, object]],
    limit: int,
) -> list[dict[str, object]]:
    remaining = max(0, limit)
    result = [dict(message) for message in messages]
    for message in reversed(result):
        content = message.get("content")
        if message.get("role") != "user" or not isinstance(content, list):
            continue
        kept = []
        for block in content:
            is_image = isinstance(block, dict) and block.get("type") == "image_url"
            if not is_image or remaining > 0:
                kept.append(block)
                if is_image:
                    remaining -= 1
        message["content"] = kept
    return result


def message_attachments(session: Session, message_id: str) -> list[MessageAttachment]:
    return list(
        session.scalars(
            select(MessageAttachment)
            .where(MessageAttachment.message_id == message_id)
            .order_by(MessageAttachment.ordinal)
        )
    )


def vision_warnings(
    attachments: list[MessageAttachment],
    *,
    supports_vision: bool,
) -> list[str]:
    if supports_vision or not any(item.is_image for item in attachments):
        return []
    return ["当前模型未启用图片识别；图片已作为普通附件发送，不会作为视觉输入。"]


def cleanup_unreferenced_blobs(session: Session, storage_keys: set[str] | None = None) -> None:
    root = get_settings().chat_attachment_dir
    keys = (
        storage_keys
        if storage_keys is not None
        else {
            path.name
            for path in root.iterdir()
            if path.is_file() and re.fullmatch(r"[0-9a-f]{64}", path.name)
        }
    )
    for key in keys:
        referenced = session.scalar(
            select(func.count(MessageAttachment.id)).where(MessageAttachment.storage_key == key)
        )
        queued = session.scalar(
            select(func.count(FollowUpAttachment.id)).where(
                FollowUpAttachment.storage_key == key
            )
        )
        if not referenced and not queued:
            (root / key).unlink(missing_ok=True)


def conversation_storage_keys(
    session: Session,
    conversation_ids: list[str],
) -> set[str]:
    if not conversation_ids:
        return set()
    message_keys = set(
        session.scalars(
            select(MessageAttachment.storage_key)
            .join(Message, Message.id == MessageAttachment.message_id)
            .where(Message.conversation_id.in_(conversation_ids))
            .distinct()
        )
    )
    followup_keys = set(
        session.scalars(
            select(FollowUpAttachment.storage_key)
            .join(
                ConversationFollowUp,
                ConversationFollowUp.id == FollowUpAttachment.followup_id,
            )
            .where(ConversationFollowUp.conversation_id.in_(conversation_ids))
            .distinct()
        )
    )
    return message_keys | followup_keys
