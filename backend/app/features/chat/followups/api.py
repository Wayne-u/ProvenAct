from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.features.chat.attachments import (
    cleanup_unreferenced_blobs,
    discard_staged,
    stage_attachments,
)
from app.features.chat.followups.models import ConversationFollowUp
from app.features.chat.followups.schemas import FollowUpRead, FollowUpWrite, SteerCreate
from app.features.chat.followups.service import (
    FollowUpConflict,
    begin_edit,
    cancel_edit,
    create_followup,
    delete_followup,
    followup_read,
    lock_conversation,
    save_edit,
)
from app.persistence.database import get_session
from app.persistence.models import Conversation, utcnow
from app.features.chat.runs.events import add_event
from app.features.chat.runs.locking import claim_run_project_write
from app.features.chat.runs.models import ConversationRun, ToolApproval
from app.features.chat.runs.tool_session import supersede_pending_tool_batch
from app.features.chat.scope import ScopeError


router = APIRouter(tags=["conversation-followups"])


def _body(payload: str) -> FollowUpWrite:
    try:
        return FollowUpWrite.model_validate_json(payload)
    except ValidationError as exc:
        raise HTTPException(
            422, {"code": "validation_error", "message": "排队消息参数无效"}
        ) from exc


def _conflict(exc: FollowUpConflict) -> HTTPException:
    return HTTPException(409, {"code": exc.code, "message": str(exc)})


def _scope_error(exc: ScopeError) -> HTTPException:
    return HTTPException(exc.status_code, {"code": exc.code, "message": str(exc)})


@router.get("/conversations/{conversation_id}/follow-ups", response_model=list[FollowUpRead])
def list_followups(conversation_id: str, session: Session = Depends(get_session)):
    if not session.get(Conversation, conversation_id):
        raise HTTPException(404, "对话不存在")
    items = list(
        session.scalars(
            select(ConversationFollowUp)
            .where(
                ConversationFollowUp.conversation_id == conversation_id,
                ConversationFollowUp.status.in_({"pending", "editing"}),
            )
            .order_by(ConversationFollowUp.queue_position)
        )
    )
    return [followup_read(session, item) for item in items]


@router.post(
    "/conversations/{conversation_id}/follow-ups",
    response_model=FollowUpRead,
    status_code=201,
)
async def enqueue_followup(
    conversation_id: str,
    payload: str = Form(...),
    files: list[UploadFile] = File(default=[]),
    session: Session = Depends(get_session),
):
    body = _body(payload)
    try:
        staged = await stage_attachments(files, body.attachment_ordinals)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    keys = {item.sha256 for item in staged}
    committed = False
    try:
        try:
            item = create_followup(session, conversation_id, body, staged)
            session.commit()
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except FollowUpConflict as exc:
            raise _conflict(exc) from exc
        except ScopeError as exc:
            raise _scope_error(exc) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except IntegrityError as exc:
            session.rollback()
            raise HTTPException(
                409,
                {"code": "FOLLOWUP_QUEUE_CHANGED", "message": "排队状态已变化，请重试"},
            ) from exc
        committed = True
        session.refresh(item)
        return followup_read(session, item)
    finally:
        discard_staged(staged)
        if not committed and keys:
            session.rollback()
            cleanup_unreferenced_blobs(session, keys)


@router.post(
    "/conversations/{conversation_id}/follow-ups/{followup_id}/edit",
    response_model=FollowUpRead,
)
def edit_followup(
    conversation_id: str,
    followup_id: str,
    session: Session = Depends(get_session),
):
    try:
        item = begin_edit(session, conversation_id, followup_id)
        session.commit()
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except FollowUpConflict as exc:
        raise _conflict(exc) from exc
    session.refresh(item)
    return followup_read(session, item)


@router.put(
    "/conversations/{conversation_id}/follow-ups/{followup_id}",
    response_model=FollowUpRead,
)
async def update_followup(
    conversation_id: str,
    followup_id: str,
    payload: str = Form(...),
    files: list[UploadFile] = File(default=[]),
    session: Session = Depends(get_session),
):
    body = _body(payload)
    try:
        staged = await stage_attachments(files, body.attachment_ordinals)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    new_keys = {item.sha256 for item in staged}
    removed_keys: set[str] = set()
    committed = False
    try:
        try:
            item, removed_keys = save_edit(
                session, conversation_id, followup_id, body, staged
            )
            session.commit()
        except FollowUpConflict as exc:
            raise _conflict(exc) from exc
        except ScopeError as exc:
            raise _scope_error(exc) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        committed = True
        session.refresh(item)
        if removed_keys:
            cleanup_unreferenced_blobs(session, removed_keys)
        return followup_read(session, item)
    finally:
        discard_staged(staged)
        if not committed and new_keys:
            session.rollback()
            cleanup_unreferenced_blobs(session, new_keys)


@router.post(
    "/conversations/{conversation_id}/follow-ups/{followup_id}/cancel-edit",
    response_model=FollowUpRead,
)
def restore_followup(
    conversation_id: str,
    followup_id: str,
    session: Session = Depends(get_session),
):
    try:
        item = cancel_edit(session, conversation_id, followup_id)
        session.commit()
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except FollowUpConflict as exc:
        raise _conflict(exc) from exc
    session.refresh(item)
    return followup_read(session, item)


@router.delete("/conversations/{conversation_id}/follow-ups/{followup_id}", status_code=204)
def remove_followup(
    conversation_id: str,
    followup_id: str,
    session: Session = Depends(get_session),
):
    try:
        keys = delete_followup(session, conversation_id, followup_id)
        session.commit()
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except FollowUpConflict as exc:
        raise _conflict(exc) from exc
    cleanup_unreferenced_blobs(session, keys)
    return Response(status_code=204)


@router.post("/runs/{run_id}/steer", response_model=FollowUpRead)
def steer_run(
    run_id: str,
    body: SteerCreate,
    session: Session = Depends(get_session),
):
    if not claim_run_project_write(session, run_id):
        raise HTTPException(404, "运行不存在")
    run = session.get(ConversationRun, run_id)
    if not run:
        raise HTTPException(404, "运行不存在")
    if run.run_kind != "agent":
        raise HTTPException(
            409,
            {"code": "STEER_UNSUPPORTED", "message": "当前运行类型不支持用户引导"},
        )
    claimed_run = session.execute(
        update(ConversationRun)
        .where(
            ConversationRun.id == run_id,
            ConversationRun.status.in_(
                {"queued", "running", "waiting_task", "awaiting_approval"}
            ),
            ConversationRun.generation_id == body.generation_id,
        )
        .values(updated_at=ConversationRun.updated_at)
    )
    if claimed_run.rowcount != 1:
        session.rollback()
        raise HTTPException(
            409,
            {"code": "STEER_TARGET_CHANGED", "message": "当前运行已结束或 generation 已变化"},
        )
    lock_conversation(session, run.conversation_id)
    item = session.get(ConversationFollowUp, body.followup_id)
    if not run or not item or item.conversation_id != run.conversation_id:
        raise HTTPException(404, "运行或排队消息不存在")
    if (
        item.branch_id != run.branch_id
        or item.mode != "queue"
        or item.status != "pending"
    ):
        raise HTTPException(
            409,
            {"code": "STEER_TARGET_CHANGED", "message": "当前运行或排队消息状态已变化"},
        )
    item.mode = "steer"
    item.target_run_id = run.id
    item.target_generation_id = run.generation_id
    item.updated_at = utcnow()
    if run.status == "awaiting_approval":
        session.execute(
            update(ToolApproval)
            .where(ToolApproval.run_id == run.id, ToolApproval.status == "pending")
            .values(status="canceled", decision="superseded", decided_at=utcnow())
        )
        run.tool_checkpoint_json = supersede_pending_tool_batch(run.tool_checkpoint_json)
    if run.status in {"waiting_task", "awaiting_approval"}:
        run.status = "queued"
        run.stage = "chatting"
        run.current_activity = "已收到用户引导，等待继续"
    add_event(
        session,
        run.id,
        "guidance_pending",
        "已收到用户引导",
        status="running",
        detail=item.content[:500],
    )
    session.commit()
    session.refresh(item)
    return followup_read(session, item)
