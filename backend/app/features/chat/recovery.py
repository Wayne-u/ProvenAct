from __future__ import annotations

import json
import logging

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ...persistence.models import Message
from ...runtime.tool_artifacts import staged_run_artifact_cleanups
from .models import ConversationRun, RunEvent, ToolExecution
from .run_lifecycle import mark_run_canceled, mark_run_failed


INTERRUPTED_MUTATION_ERROR = (
    "服务在修改型工具运行期间中断，工具结果无法确认；为避免重复副作用，未自动重试"
)
INVALID_CHECKPOINT_ERROR = "服务重启时检测到损坏的工具检查点，未自动恢复"
logger = logging.getLogger(__name__)


def recover_staged_run_artifact_cleanups(session: Session) -> None:
    for cleanup in staged_run_artifact_cleanups():
        run = session.get(ConversationRun, cleanup.run_id)
        if run is not None and run.attempt_revision < cleanup.revision:
            cleanup.restore()
            continue
        try:
            cleanup.discard()
        except OSError:
            logger.exception(
                "Failed to remove committed run artifact cleanup",
                extra={"run_id": cleanup.run_id, "revision": cleanup.revision},
            )


def _checkpoint_state(checkpoint_json: str) -> tuple[bool, set[str]]:
    checkpoint = json.loads(checkpoint_json or "{}")
    if not checkpoint:
        return False, set()
    if not isinstance(checkpoint, dict):
        raise ValueError("聊天工具检查点不是 JSON 对象")
    state = checkpoint.get("state")
    if not isinstance(state, dict) or not isinstance(state.get("groups"), list):
        raise ValueError("聊天工具检查点缺少有效 groups")
    completed: set[str] = set()
    for group in state["groups"]:
        if not isinstance(group, dict):
            raise ValueError("聊天工具检查点包含无效 group")
        assistant = group.get("assistant")
        results = group.get("results")
        if not isinstance(assistant, dict) or not isinstance(results, list):
            raise ValueError("聊天工具检查点包含不完整 group")
        tool_calls = assistant.get("tool_calls")
        if not isinstance(tool_calls, list) or not all(
            isinstance(item, dict) for item in tool_calls
        ):
            raise ValueError("聊天工具检查点包含无效 tool_calls")
        if not all(isinstance(item, dict) for item in results):
            raise ValueError("聊天工具检查点包含无效 results")
        expected = {
            str(item.get("id") or "")
            for item in tool_calls
        }
        actual = {
            str(item.get("tool_call_id") or "")
            for item in results
        }
        if not expected or "" in expected or expected != actual:
            raise ValueError("聊天工具检查点 group 的调用结果不完整")
        completed.update(expected)
    return True, completed


def _prepare_read_only_replay(
    session: Session,
    run: ConversationRun,
    executions: list[ToolExecution],
    has_checkpoint: bool,
    checkpoint_call_ids: set[str],
) -> None:
    if has_checkpoint:
        replayed_ids = [
            item.id for item in executions if item.call_id not in checkpoint_call_ids
        ]
        if replayed_ids:
            session.execute(
                delete(RunEvent).where(RunEvent.tool_execution_id.in_(replayed_ids))
            )
            session.execute(delete(ToolExecution).where(ToolExecution.id.in_(replayed_ids)))
    else:
        session.execute(delete(RunEvent).where(RunEvent.run_id == run.id))
        session.execute(delete(ToolExecution).where(ToolExecution.run_id == run.id))
        run.tool_calls_used = 0
        run.started_at = None
    run.status = "queued"
    run.stage = "queued"
    run.current_activity = (
        "服务重启后从只读检查点恢复" if has_checkpoint else "服务重启后重新执行只读运行"
    )
    assistant = session.get(Message, run.assistant_message_id)
    if assistant:
        assistant.status = "queued"
        assistant.content = ""
        assistant.citations_json = "[]"


def recover_interrupted_chat_runs(session: Session) -> None:
    runs = list(
        session.scalars(
            select(ConversationRun).where(
                ConversationRun.mode == "chat",
                ConversationRun.status == "running",
            )
        )
    )
    for run in runs:
        try:
            has_checkpoint, checkpoint_call_ids = _checkpoint_state(
                run.tool_checkpoint_json
            )
        except ValueError as exc:
            assistant = session.get(Message, run.assistant_message_id)
            mark_run_failed(
                session,
                run,
                assistant,
                f"{INVALID_CHECKPOINT_ERROR}：{exc}",
            )
            continue
        executions = list(
            session.scalars(
                select(ToolExecution).where(ToolExecution.run_id == run.id)
            )
        )
        if any(
            item.effect != "read_only"
            and item.side_effect_started
            and not (
                item.status == "succeeded"
                and item.call_id in checkpoint_call_ids
            )
            for item in executions
        ):
            assistant = session.get(Message, run.assistant_message_id)
            mark_run_failed(
                session,
                run,
                assistant,
                INTERRUPTED_MUTATION_ERROR,
            )
            continue
        _prepare_read_only_replay(
            session,
            run,
            executions,
            has_checkpoint,
            checkpoint_call_ids,
        )


def recover_canceling_runs(session: Session) -> None:
    runs = list(
        session.scalars(
            select(ConversationRun).where(ConversationRun.status == "canceling")
        )
    )
    for run in runs:
        assistant = session.get(Message, run.assistant_message_id)
        mark_run_canceled(session, run, assistant)
