from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.persistence.database import SessionLocal, get_session
from app.persistence.models import Conversation, Message, ModelProfile
from app.runtime.tools.artifacts import resolve_artifact
from app.features.projects.models import Project
from app.features.chat.context.compaction import maintain_context
from app.features.chat.context.compaction_commit import (
    ContextCompactionConflict,
    ContextCompactionError,
)
from app.features.chat.context.models import ContextArtifact, RunCheckpoint
from app.features.chat.runs.checkpoints import create_terminal_checkpoint
from app.features.chat.runs.models import (
    ACTIVE_RUN_STATUSES,
    ConversationRun,
    RunEvent,
    ToolExecution,
)
from app.features.chat.api.schemas import (
    ConversationRunRead,
    RunAccepted,
    RunCreate,
    RunEventRead,
)
from app.features.chat.api.presenters import (
    TERMINAL_STATUSES,
    active_project_run,
    event_read,
    json_value,
    run_read,
)
from app.features.tasks.registry import task_registry
from app.features.tasks.models import RuntimeTask
from app.features.tasks.output import task_output_path
from app.features.chat.runs.lifecycle import create_conversation_run
from app.features.chat.runs.lifecycle import mark_run_canceled
from app.features.chat.scope import (
    RunScopeSnapshot,
    ScopeError,
    snapshot_references,
    validate_persisted_scope,
)
from app.features.chat.runs.events import (
    add_event,
    subscribe_run_stream,
    unsubscribe_run_stream,
)
from app.features.chat.runs.locking import claim_run_project_write
from app.features.skills.runtime import SkillActivation
from app.features.chat.attachments import (
    cleanup_unreferenced_blobs,
    discard_staged,
    message_attachments,
    stage_attachments,
    vision_warnings,
)

router = APIRouter(tags=["conversation-runs"])


def _is_active_run_conflict(exc: IntegrityError) -> bool:
    return "UNIQUE constraint failed: conversation_runs.conversation_id" in str(exc.orig)


@router.post("/conversations/{conversation_id}/runs", response_model=RunAccepted, status_code=202)
async def create_run(
    conversation_id: str,
    payload: str = Form(...),
    files: list[UploadFile] = File(default=[]),
    session: Session = Depends(get_session),
):
    try:
        body = RunCreate.model_validate_json(payload)
    except ValidationError as exc:
        raise HTTPException(
            422,
            {"code": "validation_error", "message": "运行参数无效"},
        ) from exc
    if not body.content.strip() and not files:
        raise HTTPException(422, "消息正文和附件不能同时为空")
    conversation = session.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "对话不存在")
    if conversation.archived_at is not None:
        raise HTTPException(409, "对话已归档，请先恢复")
    if conversation.active_head_run_id:
        head = session.get(ConversationRun, conversation.active_head_run_id)
        if (
            head
            and head.status in TERMINAL_STATUSES
            and not session.scalar(select(RunCheckpoint).where(RunCheckpoint.run_id == head.id))
        ):
            await create_terminal_checkpoint(head.id)
            session.expire_all()
            conversation = session.get(Conversation, conversation_id)
    try:
        staged = await stage_attachments(files, body.attachment_ordinals)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    storage_keys = {item.sha256 for item in staged}
    committed = False
    try:
        current_content = body.content.strip() or "\n".join(
            f"[Attachment #{item.ordinal}] {item.display_name}" for item in staged
        )
        try:
            await maintain_context(
                conversation_id,
                current_content=current_content,
                references=body.references,
                profile_id=body.chat_profile_id,
                requested_skill=body.requested_skill,
                skill_arguments=body.skill_arguments,
            )
            session.expire_all()
            conversation = session.get(Conversation, conversation_id)
            run = create_conversation_run(session, conversation, body, staged)
            session.commit()
        except ContextCompactionConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ContextCompactionError as exc:
            raise HTTPException(502, str(exc)) from exc
        except ScopeError as exc:
            raise HTTPException(
                exc.status_code,
                {"code": exc.code, "message": str(exc)},
            ) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except IntegrityError as exc:
            session.rollback()
            if not _is_active_run_conflict(exc):
                raise
            raise HTTPException(
                409,
                {"code": "run_already_active", "message": "当前会话已有运行中的任务"},
            ) from exc
        committed = True
        session.refresh(run)
        profile = session.get(ModelProfile, run.model_profile_id)
        attachments = message_attachments(session, run.user_message_id)
        return RunAccepted(
            run=run_read(session, run),
            user_message_id=run.user_message_id,
            assistant_message_id=run.assistant_message_id,
            warnings=vision_warnings(
                attachments,
                supports_vision=bool(profile and profile.supports_vision),
            ),
        )
    finally:
        discard_staged(staged)
        if not committed and storage_keys:
            session.rollback()
            cleanup_unreferenced_blobs(session, storage_keys)


@router.get("/runs/{run_id}", response_model=ConversationRunRead)
def get_run(run_id: str, session: Session = Depends(get_session)):
    run = active_project_run(session, run_id)
    return run_read(session, run)


@router.get("/runs/{run_id}/events", response_model=list[RunEventRead])
def get_events(
    run_id: str,
    after_id: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
):
    active_project_run(session, run_id)
    events = list(
        session.scalars(
            select(RunEvent)
            .where(RunEvent.run_id == run_id, RunEvent.id > after_id)
            .order_by(RunEvent.id)
        )
    )
    return [event_read(session, event) for event in events]


@router.get("/tool-executions/{execution_id}/output", response_class=FileResponse)
def get_tool_output(execution_id: str, session: Session = Depends(get_session)):
    execution = session.scalar(
        select(ToolExecution)
        .join(ConversationRun, ConversationRun.id == ToolExecution.run_id)
        .join(Conversation, Conversation.id == ConversationRun.conversation_id)
        .join(Project, Project.id == Conversation.project_id)
        .where(ToolExecution.id == execution_id, Project.archived_at.is_(None))
    )
    if not execution:
        raise HTTPException(404, "工具输出不存在")
    task = session.scalar(
        select(RuntimeTask).where(
            RuntimeTask.run_id == execution.run_id,
            RuntimeTask.call_id == execution.call_id,
        )
    )
    if task:
        path = task_output_path(task.run_id, task.call_id)
        if not path.is_file():
            raise HTTPException(404, "工具输出不存在")
        return FileResponse(path, media_type="text/plain; charset=utf-8")
    artifact_path = json_value(execution.result_json, {}).get("artifact_path")
    if not artifact_path:
        raise HTTPException(404, "工具输出不存在")
    artifact = session.scalar(
        select(ContextArtifact).where(ContextArtifact.storage_key == artifact_path)
    )
    if not artifact:
        raise HTTPException(404, "工具输出不存在")
    path = resolve_artifact(artifact_path)
    if not path.is_file():
        raise HTTPException(404, "工具输出不存在")
    return FileResponse(path, media_type=artifact.media_type)


def _sse(event: str, payload: object, event_id: int | None = None) -> str:
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: {event}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


async def _stream(run_id: str, after_id: int):
    last_id = after_id
    last_write = time.monotonic()
    signal = subscribe_run_stream(run_id)
    try:
        while True:
            signal.clear()
            with SessionLocal() as session:
                run = session.get(ConversationRun, run_id)
                if not run:
                    yield _sse("error", {"message": "运行不存在"})
                    return
                events = list(
                    session.scalars(
                        select(RunEvent)
                        .where(RunEvent.run_id == run_id, RunEvent.id > last_id)
                        .order_by(RunEvent.id)
                    )
                )
                for item in events:
                    event = event_read(session, item)
                    last_id = item.id
                    last_write = time.monotonic()
                    yield _sse(item.event_type, event.model_dump(mode="json"), item.id)
                if run.status in TERMINAL_STATUSES and not events:
                    return
            if time.monotonic() - last_write >= 10:
                last_write = time.monotonic()
                yield ": heartbeat\n\n"
            try:
                await asyncio.wait_for(signal.wait(), timeout=0.1)
            except TimeoutError:
                pass
    finally:
        unsubscribe_run_stream(run_id, signal)


@router.get("/runs/{run_id}/stream")
def stream_run(run_id: str, after_id: int = Query(default=0, ge=0)):
    with SessionLocal() as session:
        active_project_run(session, run_id)
    return StreamingResponse(
        _stream(run_id, after_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/runs/{run_id}/cancel", response_model=ConversationRunRead)
async def cancel_run(run_id: str, session: Session = Depends(get_session)):
    claim_run_project_write(session, run_id)
    run = active_project_run(session, run_id)
    if run.status in TERMINAL_STATUSES:
        return run_read(session, run)
    waiting_for_task = run.status == "waiting_task"
    if run.status != "running":
        mark_run_canceled(session, run, session.get(Message, run.assistant_message_id))
    else:
        run.status = "canceling"
        run.current_activity = "正在取消"
    session.commit()
    if waiting_for_task:
        await task_registry.cancel_join_tasks(run.id)
        session.expire_all()
        run = active_project_run(session, run_id)
    if run.status == "canceling":
        from app.background.worker import worker

        if not worker.cancel_conversation_run(run.id):
            mark_run_canceled(session, run, session.get(Message, run.assistant_message_id))
            session.commit()
    return run_read(session, run)


@router.post("/runs/{run_id}/restart", response_model=ConversationRunRead)
async def restart_run(run_id: str, session: Session = Depends(get_session)):
    run = active_project_run(session, run_id)
    if run.run_kind == "manual_shell":
        raise HTTPException(409, "手动 Shell 不能重启，请重新输入命令")
    conversation = session.get(Conversation, run.conversation_id)
    if not conversation:
        raise HTTPException(409, "运行所属项目或消息不存在")
    if conversation.archived_at is not None:
        raise HTTPException(409, "对话已归档，请先恢复")
    session.refresh(run)
    if run.status not in TERMINAL_STATUSES:
        raise HTTPException(409, "运行中的任务不能重新开始")
    other_active_run = session.scalar(
        select(ConversationRun.id)
        .where(
            ConversationRun.conversation_id == run.conversation_id,
            ConversationRun.id != run.id,
            ConversationRun.status.in_(ACTIVE_RUN_STATUSES),
        )
        .limit(1)
    )
    if other_active_run:
        raise HTTPException(409, "该对话已有活动运行，不能重新开始旧运行")
    await create_terminal_checkpoint(run.id)
    session.expire_all()
    run = active_project_run(session, run_id)
    conversation = session.get(Conversation, run.conversation_id)
    if not claim_run_project_write(session, run_id):
        raise HTTPException(409, "运行所属项目不可用")
    session.refresh(run)
    user_message = session.get(Message, run.user_message_id)
    if not user_message:
        raise HTTPException(409, "运行所属项目或消息不存在")
    try:
        snapshot = RunScopeSnapshot.model_validate_json(run.scope_json)
        validate_persisted_scope(
            session,
            conversation.project_id,
            snapshot,
            run.workspace_root,
        )
    except ScopeError as exc:
        raise HTTPException(
            exc.status_code,
            {"code": exc.code, "message": str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(409, "运行作用域快照无效") from exc
    try:
        prior_skill = (
            SkillActivation.model_validate_json(run.active_skill_json)
            if run.active_skill_json != "{}"
            else None
        )
        new_run = create_conversation_run(
            session,
            conversation,
            RunCreate(
                content=user_message.content,
                chat_profile_id=run.model_profile_id,
                thinking_effort=run.thinking_effort,
                permission_mode=run.permission_mode,
                agent_mode=run.agent_mode,
                references=snapshot_references(snapshot),
                requested_skill=(
                    prior_skill.skill.name
                    if prior_skill and prior_skill.invocation == "manual"
                    else None
                ),
                skill_arguments=(
                    prior_skill.arguments
                    if prior_skill and prior_skill.invocation == "manual"
                    else ""
                ),
            ),
            attachment_source_message_id=user_message.id,
        )
    except ScopeError as exc:
        raise HTTPException(
            exc.status_code,
            {"code": exc.code, "message": str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    new_run.retry_of_run_id = run.id
    new_run.scope_json = snapshot.model_dump_json()
    add_event(session, new_run.id, "retry", "已从历史运行创建新尝试")
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "当前会话已有运行中的任务") from exc
    except Exception:
        session.rollback()
        raise
    session.refresh(new_run)
    return run_read(session, new_run)
