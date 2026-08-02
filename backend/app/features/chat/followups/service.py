from __future__ import annotations

import json

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.features.chat.attachments import StagedAttachment, store_staged
from app.features.chat.followups.models import ConversationFollowUp, FollowUpAttachment
from app.features.chat.followups.schemas import FollowUpRead, FollowUpWrite
from app.features.chat.runs.models import ACTIVE_RUN_STATUSES, ConversationRun
from app.features.chat.scope import resolve_run_scope
from app.persistence.models import Conversation, ModelProfile, utcnow


MAX_PENDING_FOLLOWUPS = 3


class FollowUpConflict(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def lock_conversation(session: Session, conversation_id: str) -> Conversation:
    session.execute(
        update(Conversation)
        .where(Conversation.id == conversation_id)
        .values(updated_at=Conversation.updated_at)
    )
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise LookupError("对话不存在")
    return conversation


def followup_attachments(session: Session, followup_id: str) -> list[FollowUpAttachment]:
    return list(
        session.scalars(
            select(FollowUpAttachment)
            .where(FollowUpAttachment.followup_id == followup_id)
            .order_by(FollowUpAttachment.ordinal)
        )
    )


def followup_read(session: Session, item: ConversationFollowUp) -> FollowUpRead:
    return FollowUpRead(
        id=item.id,
        conversation_id=item.conversation_id,
        branch_id=item.branch_id,
        mode=item.mode,
        status=item.status,
        content=item.content,
        composer_text=item.composer_text,
        mentions=json.loads(item.mentions_json),
        references=json.loads(item.references_json),
        model_profile_id=item.model_profile_id,
        thinking_effort=item.thinking_effort,
        permission_mode=item.permission_mode,
        agent_mode=item.agent_mode,
        requested_skill=item.requested_skill,
        skill_arguments=item.skill_arguments,
        target_run_id=item.target_run_id,
        promoted_run_id=item.promoted_run_id,
        attachments=followup_attachments(session, item.id),
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def _profile_id(session: Session, conversation: Conversation, requested: str | None) -> str:
    profile = session.get(ModelProfile, requested or conversation.chat_profile_id)
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise ValueError("对话模型配置无效")
    return profile.id


def _active_run(session: Session, conversation_id: str) -> ConversationRun | None:
    return session.scalar(
        select(ConversationRun).where(
            ConversationRun.conversation_id == conversation_id,
            ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
        )
    )


def _validate_attachments(
    body: FollowUpWrite,
    staged: list[StagedAttachment],
) -> None:
    if len(staged) != len(body.attachment_ordinals):
        raise ValueError("附件序号与文件数量不一致")
    ordinals = [item.ordinal for item in body.retained_attachments] + body.attachment_ordinals
    if len(ordinals) > 10 or any(value < 1 for value in ordinals):
        raise ValueError("每条消息最多添加 10 个附件")
    if len(set(ordinals)) != len(ordinals):
        raise ValueError("附件序号必须为不重复的正整数")


def _write_fields(
    item: ConversationFollowUp,
    conversation: Conversation,
    body: FollowUpWrite,
    profile_id: str,
) -> None:
    item.content = body.content
    item.composer_text = body.composer_text
    item.mentions_json = json.dumps(
        [mention.model_dump(mode="json") for mention in body.mentions],
        ensure_ascii=False,
    )
    item.references_json = json.dumps(
        [reference.model_dump(mode="json") for reference in body.references],
        ensure_ascii=False,
    )
    item.model_profile_id = profile_id
    item.thinking_effort = body.thinking_effort
    item.permission_mode = body.permission_mode or conversation.permission_mode
    item.agent_mode = body.agent_mode or conversation.agent_mode
    item.requested_skill = body.requested_skill
    item.skill_arguments = body.skill_arguments
    item.updated_at = utcnow()


def _validate_references(
    session: Session,
    conversation: Conversation,
    body: FollowUpWrite,
) -> None:
    resolve_run_scope(session, conversation.project_id, body.references)


def _add_staged_attachments(
    session: Session,
    followup_id: str,
    staged: list[StagedAttachment],
) -> None:
    store_staged(staged)
    for source in staged:
        session.add(
            FollowUpAttachment(
                followup_id=followup_id,
                ordinal=source.ordinal,
                display_name=source.display_name,
                mime_type=source.mime_type,
                size_bytes=source.size_bytes,
                sha256=source.sha256,
                storage_key=source.sha256,
                is_image=source.is_image,
            )
        )


def create_followup(
    session: Session,
    conversation_id: str,
    body: FollowUpWrite,
    staged: list[StagedAttachment],
) -> ConversationFollowUp:
    conversation = lock_conversation(session, conversation_id)
    if conversation.archived_at is not None:
        raise FollowUpConflict("CONVERSATION_ARCHIVED", "对话已归档，请先恢复")
    if not _active_run(session, conversation.id):
        raise FollowUpConflict("RUN_NOT_ACTIVE", "当前对话没有运行中的任务")
    _validate_references(session, conversation, body)
    pending = session.scalar(
        select(func.count(ConversationFollowUp.id)).where(
            ConversationFollowUp.conversation_id == conversation.id,
            ConversationFollowUp.mode == "queue",
            ConversationFollowUp.status.in_({"pending", "editing"}),
        )
    )
    if int(pending or 0) >= MAX_PENDING_FOLLOWUPS:
        raise FollowUpConflict("FOLLOWUP_QUEUE_FULL", "每个对话最多排队 3 条消息")
    _validate_attachments(body, staged)
    if not body.content.strip() and not staged:
        raise ValueError("消息正文和附件不能同时为空")
    if body.retained_attachments:
        raise ValueError("新排队消息不能复用服务端附件")
    if not conversation.current_branch_id or not conversation.current_generation_id:
        raise RuntimeError("会话上下文尚未初始化")
    item = ConversationFollowUp(
        conversation_id=conversation.id,
        branch_id=conversation.current_branch_id,
        generation_id=conversation.current_generation_id,
        queue_position=(
            session.scalar(
                select(func.max(ConversationFollowUp.queue_position)).where(
                    ConversationFollowUp.conversation_id == conversation.id
                )
            )
            or 0
        )
        + 1,
    )
    _write_fields(item, conversation, body, _profile_id(session, conversation, body.chat_profile_id))
    session.add(item)
    session.flush()
    _add_staged_attachments(session, item.id, staged)
    session.flush()
    return item


def begin_edit(session: Session, conversation_id: str, followup_id: str) -> ConversationFollowUp:
    conversation = lock_conversation(session, conversation_id)
    item = session.get(ConversationFollowUp, followup_id)
    if not item or item.conversation_id != conversation.id or item.mode != "queue":
        raise LookupError("排队消息不存在")
    editing = session.scalar(
        select(ConversationFollowUp.id).where(
            ConversationFollowUp.conversation_id == conversation.id,
            ConversationFollowUp.status == "editing",
            ConversationFollowUp.id != item.id,
        )
    )
    if editing:
        raise FollowUpConflict(
            "FOLLOWUP_ALREADY_EDITING", "当前对话已有一条消息正在编辑"
        )
    if item.status != "pending":
        raise FollowUpConflict("FOLLOWUP_NOT_PENDING", "排队消息状态已变化")
    item.status = "editing"
    item.updated_at = utcnow()
    session.flush()
    return item


def save_edit(
    session: Session,
    conversation_id: str,
    followup_id: str,
    body: FollowUpWrite,
    staged: list[StagedAttachment],
) -> tuple[ConversationFollowUp, set[str]]:
    conversation = lock_conversation(session, conversation_id)
    item = session.get(ConversationFollowUp, followup_id)
    if not item or item.conversation_id != conversation.id or item.status != "editing":
        raise FollowUpConflict("FOLLOWUP_NOT_EDITING", "排队消息不在编辑状态")
    _validate_references(session, conversation, body)
    _validate_attachments(body, staged)
    if not body.content.strip() and not body.retained_attachments and not staged:
        raise ValueError("消息正文和附件不能同时为空")
    existing = {attachment.id: attachment for attachment in followup_attachments(session, item.id)}
    retained_ids = {entry.id for entry in body.retained_attachments}
    if not retained_ids.issubset(existing):
        raise ValueError("待保留的附件不属于当前排队消息")
    removed_keys = {
        attachment.storage_key
        for attachment_id, attachment in existing.items()
        if attachment_id not in retained_ids
    }
    for attachment in existing.values():
        if attachment.id not in retained_ids:
            session.delete(attachment)
        else:
            attachment.ordinal = -attachment.ordinal
    session.flush()
    for entry in body.retained_attachments:
        existing[entry.id].ordinal = entry.ordinal
    _add_staged_attachments(session, item.id, staged)
    _write_fields(item, conversation, body, _profile_id(session, conversation, body.chat_profile_id))
    item.status = "pending"
    session.flush()
    return item, removed_keys


def cancel_edit(session: Session, conversation_id: str, followup_id: str) -> ConversationFollowUp:
    lock_conversation(session, conversation_id)
    item = session.get(ConversationFollowUp, followup_id)
    if not item or item.conversation_id != conversation_id:
        raise LookupError("排队消息不存在")
    if item.status != "editing":
        raise FollowUpConflict("FOLLOWUP_NOT_EDITING", "排队消息不在编辑状态")
    item.status = "pending"
    item.updated_at = utcnow()
    session.flush()
    return item


def delete_followup(
    session: Session,
    conversation_id: str,
    followup_id: str,
) -> set[str]:
    lock_conversation(session, conversation_id)
    item = session.get(ConversationFollowUp, followup_id)
    if not item or item.conversation_id != conversation_id or item.mode != "queue":
        raise LookupError("排队消息不存在")
    if item.status not in {"pending", "editing"}:
        raise FollowUpConflict("FOLLOWUP_ALREADY_CONSUMED", "排队消息已被处理")
    keys = {attachment.storage_key for attachment in followup_attachments(session, item.id)}
    session.delete(item)
    session.flush()
    return keys


def clear_unconsumed_followups(session: Session, conversation_id: str) -> set[str]:
    ids = select(ConversationFollowUp.id).where(
        ConversationFollowUp.conversation_id == conversation_id,
        ConversationFollowUp.status.in_({"pending", "editing"}),
    )
    keys = set(
        session.scalars(
            select(FollowUpAttachment.storage_key).where(
                FollowUpAttachment.followup_id.in_(ids)
            )
        )
    )
    session.execute(delete(ConversationFollowUp).where(ConversationFollowUp.id.in_(ids)))
    return keys
