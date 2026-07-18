from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...persistence.models import Conversation, Message
from ...runtime.internal_protocol import contains_internal_tool_protocol
from .models import ConversationRun, ToolExecution


def _safe_text(value: object, limit: int = 8_000) -> str:
    text = str(value or "").strip()
    if not text or contains_internal_tool_protocol(text):
        return ""
    return text[:limit]


def _result_summary(execution: ToolExecution) -> str:
    try:
        result = json.loads(execution.result_json or "{}")
    except json.JSONDecodeError:
        result = {}
    summary = result.get("summary") if isinstance(result, dict) else ""
    return _safe_text(summary or execution.error, 1_000)


def _synthetic_failure_summary(
    session: Session,
    run: ConversationRun,
    assistant: Message,
) -> str:
    saved_note = _safe_text(assistant.content)
    if saved_note:
        return (
            f"上一次运行状态为 {run.status}，任务没有完成。以下是当时保存的安全说明：\n"
            f"{saved_note}"
        )
    reason = _safe_text(run.error, 2_000) or (
        "用户取消了运行" if run.status == "canceled" else "运行未能完成"
    )
    executions = list(
        session.scalars(
            select(ToolExecution)
            .where(ToolExecution.run_id == run.id)
            .order_by(ToolExecution.created_at.desc())
            .limit(8)
        )
    )
    actions = [
        f"- {item.tool_name}（{item.status}）：{summary}"
        for item in reversed(executions)
        if (summary := _result_summary(item))
    ]
    action_text = "\n已记录的最近动作：\n" + "\n".join(actions) if actions else ""
    return (
        f"上一次运行状态为 {run.status}，任务没有完成。原因：{reason}。"
        f"不要假设其目标已经实现。{action_text}"
    )


def run_history_turns(
    session: Session,
    conversation: Conversation,
    messages: list[Message],
    *,
    limit: int | None = None,
) -> list[list[dict[str, Any]]]:
    by_id = {message.id: message for message in messages}
    if not by_id:
        return []
    runs_by_user = {
        run.user_message_id: run
        for run in session.scalars(
            select(ConversationRun).where(
                ConversationRun.conversation_id == conversation.id,
                ConversationRun.branch_id == conversation.current_branch_id,
                ConversationRun.user_message_id.in_(by_id),
            )
        )
    }
    candidates = []
    for message in messages:
        run = runs_by_user.get(message.id)
        if not run:
            continue
        assistant = by_id.get(run.assistant_message_id)
        if not assistant or not message.content.strip():
            continue
        if run.status == "succeeded" and (
            assistant.status != "succeeded" or not assistant.content.strip()
        ):
            continue
        if run.status not in {"succeeded", "failed", "canceled"}:
            continue
        candidates.append((run, message, assistant))
    if limit is not None:
        candidates = candidates[-limit:]

    turns: list[list[dict[str, Any]]] = []
    for run, user, assistant in candidates:
        if run.status == "succeeded":
            assistant_content = (
                "历史回答包含无效的内部工具协议，已从上下文中省略。"
                if contains_internal_tool_protocol(assistant.content)
                else assistant.content
            )
        else:
            assistant_content = _synthetic_failure_summary(session, run, assistant)
        turns.append(
            [
                {"role": "user", "content": user.content, "status": "succeeded"},
                {
                    "role": "assistant",
                    "content": assistant_content,
                    "status": "succeeded",
                },
            ]
        )
    return turns
