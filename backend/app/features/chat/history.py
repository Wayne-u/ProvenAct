from __future__ import annotations

import json

from sqlalchemy import select

from ...core.config import get_settings
from ...ingestion.chunking import truncate_tokens
from ...persistence.database import SessionLocal
from ...persistence.models import Conversation, Message, ModelProfile
from ...runtime.context import context_limits, serialized_tokens
from ..models.client import ModelClient

SUMMARY_PROMPT = """压缩下面的对话历史，保留用户目标、明确事实、已有结论、限制条件和未解决问题。
不要加入新事实，不保留工具过程，不使用 Markdown 标题。输出一段可供后续对话使用的中文摘要。"""


async def prepare_conversation_history(
    conversation_id: str,
    current_message_id: str,
    profile: ModelProfile,
) -> tuple[list[Message], str, dict[str, int]]:
    settings = get_settings()
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        current = session.get(Message, current_message_id)
        if not conversation or not current:
            raise RuntimeError("对话历史不存在")
        previous = list(
            session.scalars(
                select(Message)
                .where(
                    Message.conversation_id == conversation.id,
                    Message.created_at < current.created_at,
                )
                .order_by(Message.created_at)
            )
        )
        boundary = next(
            (
                index
                for index, item in enumerate(previous)
                if item.id == conversation.summary_until_message_id
            ),
            -1,
        )
        pending = previous[boundary + 1 :]
        summary = conversation.summary_text

    pending_payload = [
        {"role": item.role, "content": item.content}
        for item in pending
        if item.status == "succeeded" and item.content
    ]
    should_summarize = (
        len(pending_payload) >= settings.chat_summary_trigger_messages
        or serialized_tokens(pending_payload) >= settings.chat_summary_trigger_tokens
    )
    keep_messages = settings.chat_recent_turns * 2
    candidates = pending[:-keep_messages] if len(pending) > keep_messages else []
    usage = {"input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0}
    if should_summarize and candidates:
        source = [
            {"role": item.role, "content": item.content}
            for item in candidates
            if item.status == "succeeded" and item.content
        ]
        prompt = SUMMARY_PROMPT
        if summary:
            prompt += f"\n\n已有摘要：\n{summary}"
        fixed_tokens = serialized_tokens([{"role": "system", "content": prompt}])
        summary_limits = context_limits(profile, "standard", "off", fixed_tokens)
        source_budget = max(1_000, summary_limits.input_tokens - fixed_tokens)
        prompt += "\n\n待压缩历史：\n" + truncate_tokens(
            json.dumps(source, ensure_ascii=False), source_budget
        )
        summary, usage = await ModelClient(profile).complete_with_usage(
            [{"role": "system", "content": prompt}],
            max_tokens=settings.chat_summary_max_tokens,
            thinking_enabled=False,
            thinking_effort="off",
        )
        with SessionLocal() as session:
            conversation = session.get(Conversation, conversation_id)
            if conversation:
                conversation.summary_text = summary.strip()
                conversation.summary_until_message_id = candidates[-1].id
                session.commit()
        pending = pending[-keep_messages:]
    return pending, summary.strip(), usage
