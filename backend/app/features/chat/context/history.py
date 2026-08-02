from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.persistence.models import Conversation, Message
from app.features.chat.attachments import message_attachments, prompt_content
from app.runtime.context import serialized_tokens
from app.runtime.internal_protocol import contains_internal_tool_protocol

from .models import ContextGeneration
from .tail import ContextTail
from ..runs.models import ConversationRun, ToolExecution


RECENT_HISTORY_MIN_TURNS = 2
RECENT_HISTORY_MAX_TURNS = 6
RECENT_HISTORY_TARGET_TOKENS = 40_000


@dataclass(frozen=True)
class HistoryTokenBreakdown:
    total_tokens: int
    dialogue_tokens: int
    tool_context_tokens: int


class ProjectedHistoryTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    messages: list[dict[str, Any]] = Field(min_length=2)

    @model_validator(mode="after")
    def validate_boundaries(self) -> "ProjectedHistoryTurn":
        if self.messages[0].get("role") != "user" or self.messages[-1].get("role") != "assistant":
            raise ValueError("Generation 历史投影不是完整轮次")
        pending: set[str] = set()
        for message in self.messages[1:]:
            role = message.get("role")
            if pending:
                if role != "tool":
                    raise ValueError("Generation 历史投影缺少 Tool Result")
                call_id = str(message.get("tool_call_id") or "")
                if call_id not in pending:
                    raise ValueError("Generation 历史投影的工具调用不匹配")
                pending.remove(call_id)
                continue
            if role == "tool":
                raise ValueError("Generation 历史投影含孤立 Tool Result")
            calls = message.get("tool_calls") or []
            if calls:
                pending = {str(call.get("id") or "") for call in calls}
                if "" in pending or len(pending) != len(calls):
                    raise ValueError("Generation 历史投影含无效工具调用 ID")
        if pending:
            raise ValueError("Generation 历史投影缺少 Tool Result")
        return self


class GenerationHistoryProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    turns: list[ProjectedHistoryTurn] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def validate_unique_runs(self) -> "GenerationHistoryProjection":
        run_ids = [turn.run_id for turn in self.turns]
        if len(run_ids) != len(set(run_ids)):
            raise ValueError("Generation 历史投影包含重复 Run")
        return self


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
            f"上一次运行状态为 {run.status}，任务没有完成。以下是当时保存的安全说明：\n{saved_note}"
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


def assistant_history_content(
    session: Session,
    run: ConversationRun,
    assistant: Message,
) -> str:
    if run.status != "succeeded":
        return _synthetic_failure_summary(session, run, assistant)
    if contains_internal_tool_protocol(assistant.content):
        return "历史回答包含无效的内部工具协议，已从上下文中省略。"
    return assistant.content


def _is_tool_context(message: dict[str, Any]) -> bool:
    return bool(message.get("role") == "tool" or message.get("tool_calls"))


def history_token_breakdown(messages: list[dict[str, Any]]) -> HistoryTokenBreakdown:
    if not messages:
        return HistoryTokenBreakdown(0, 0, 0)
    dialogue = [message for message in messages if not _is_tool_context(message)]
    total_tokens = serialized_tokens(messages)
    dialogue_tokens = serialized_tokens(dialogue) if dialogue else 0
    return HistoryTokenBreakdown(
        total_tokens=total_tokens,
        dialogue_tokens=dialogue_tokens,
        tool_context_tokens=total_tokens - dialogue_tokens,
    )


def _run_tool_messages(run: ConversationRun) -> list[dict[str, Any]]:
    tail = ContextTail.model_validate_json(run.context_tail_json)
    return [
        dict(message) for group in tail.groups for message in (group.assistant, *group.results)
    ]


def _merge_user_content(contents: list[str | list[dict[str, object]]]):
    if all(isinstance(content, str) for content in contents):
        return "\n\n".join(str(content) for content in contents if content)
    blocks = []
    for content in contents:
        blocks.extend(
            [{"type": "text", "text": content}]
            if isinstance(content, str)
            else [dict(block) for block in content]
        )
    return blocks


def run_history_turn(
    session: Session,
    run: ConversationRun,
    user: Message,
    assistant: Message,
    *,
    supports_vision: bool = False,
) -> list[dict[str, Any]]:
    attachments = message_attachments(session, user.id)
    turn: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": prompt_content(
                user.content,
                attachments,
                run_id=run.id,
                supports_vision=supports_vision,
            ),
            "status": "succeeded",
        },
        *_run_tool_messages(run),
    ]
    from app.features.chat.followups.guidance import guidance_history_messages

    guidance = guidance_history_messages(session, run, supports_vision=supports_vision)
    if guidance:
        turn[0]["content"] = _merge_user_content(
            [turn[0]["content"], *(message["content"] for message in guidance)]
        )
    turn.append(
        {
            "role": "assistant",
            "content": assistant_history_content(session, run, assistant),
            "status": "succeeded",
        }
    )
    return turn


def select_recent_history(
    turns: list[list[dict[str, Any]]],
) -> tuple[list[list[dict[str, Any]]], int]:
    if not turns:
        return [], 0
    minimum = min(RECENT_HISTORY_MIN_TURNS, len(turns))
    selected = [list(turn) for turn in turns[-minimum:]]
    used = serialized_tokens([message for turn in selected for message in turn])
    start = len(turns) - minimum
    while start > 0 and len(selected) < RECENT_HISTORY_MAX_TURNS:
        candidate = turns[start - 1]
        candidate_tokens = serialized_tokens(candidate)
        if used + candidate_tokens > RECENT_HISTORY_TARGET_TOKENS:
            break
        selected.insert(0, candidate)
        used += candidate_tokens
        start -= 1
    return selected, used


def run_history_turns(
    session: Session,
    conversation: Conversation,
    messages: list[Message],
    *,
    limit: int | None = None,
    supports_vision: bool = False,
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
        if not assistant or (
            not message.content.strip()
            and not message_attachments(session, message.id)
        ):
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

    generation = session.get(ContextGeneration, conversation.current_generation_id)
    if not generation:
        raise RuntimeError("会话上下文 generation 无效")
    projection = GenerationHistoryProjection.model_validate_json(generation.history_projection_json)
    projected = {turn.run_id: turn.messages for turn in projection.turns}
    turns = []
    for run, user, assistant in candidates:
        if run.id in projected:
            turns.append(projected[run.id])
            continue
        turns.append(
            run_history_turn(
                session,
                run,
                user,
                assistant,
                supports_vision=supports_vision,
            )
        )
    return turns
