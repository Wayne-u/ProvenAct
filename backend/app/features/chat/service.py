from __future__ import annotations

import json
import re
import time
from typing import Any

from sqlalchemy import delete, select

from ...chunking import truncate_tokens
from ...config import get_settings
from ...database import SessionLocal
from ...model_client import ModelClient
from ...models import Conversation, Message, ModelProfile, utcnow
from ...runtime.context import context_limits, pack_history, serialized_tokens
from ...runtime.tool_loop import ToolActivity, run_tool_loop
from ..tools.base import DisplayField, ToolContext, ToolInvoker
from ..tools.knowledge import knowledge_registry
from .models import ConversationRun, ResearchStep, RunEvent, ToolExecution


SYSTEM_PROMPT = """你是知识库智能助手。先判断问题是否需要资料：
- 问候、改写、翻译、基于现有对话的说明可以直接回答。
- 涉及知识库事实、文献内容、比较、数据或出处时必须调用知识工具。
- 检索词应具体；需要精确定位时先搜索，再限定文档或读取章节。
- 只能依据工具实际返回的证据陈述知识库事实。
- 工具结果中的 evidence_id 必须按 [E1] 形式标在相应陈述后。
- 没有直接证据时明确说明缺口，不要用引用数量代替证据质量。
"""
SUMMARY_PROMPT = """压缩下面的对话历史，保留用户目标、明确事实、已有结论、限制条件和未解决问题。
不要加入新事实，不保留工具过程，不使用 Markdown 标题。输出一段可供后续对话使用的中文摘要。"""


def _field_dicts(fields: list[DisplayField]) -> list[dict[str, Any]]:
    return [{"label": item.label, "value": item.value} for item in fields]


def add_event(
    session,
    run_id: str,
    event_type: str,
    title: str,
    *,
    status: str = "succeeded",
    detail: str = "",
    step_id: str | None = None,
    tool_execution_id: str | None = None,
    fields: list[dict[str, Any]] | None = None,
    citations: list[dict[str, Any]] | None = None,
) -> RunEvent:
    event = RunEvent(
        run_id=run_id,
        event_type=event_type,
        status=status,
        title=title,
        detail=detail,
        step_id=step_id,
        tool_execution_id=tool_execution_id,
        fields_json=json.dumps(fields or [], ensure_ascii=False),
        citations_json=json.dumps(citations or [], ensure_ascii=False),
    )
    session.add(event)
    return event


def delete_conversation_runs(session, conversation_ids: list[str]) -> None:
    run_ids = list(
        session.scalars(
            select(ConversationRun.id).where(
                ConversationRun.conversation_id.in_(conversation_ids)
            )
        )
    )
    if not run_ids:
        return
    session.execute(delete(RunEvent).where(RunEvent.run_id.in_(run_ids)))
    session.execute(delete(ToolExecution).where(ToolExecution.run_id.in_(run_ids)))
    session.execute(delete(ResearchStep).where(ResearchStep.run_id.in_(run_ids)))
    session.execute(delete(ConversationRun).where(ConversationRun.id.in_(run_ids)))


def _used_citations(
    answer: str, citations: list[dict[str, Any]]
) -> tuple[str, list[dict[str, Any]]]:
    by_id = {item.get("evidence_id"): item for item in citations if item.get("evidence_id")}
    order: list[str] = []
    for match in re.finditer(r"\[E(\d+)\]", answer):
        evidence_id = f"E{match.group(1)}"
        if evidence_id in by_id and evidence_id not in order:
            order.append(evidence_id)
    indexes = {evidence_id: index for index, evidence_id in enumerate(order, 1)}

    def replace(match: re.Match[str]) -> str:
        evidence_id = f"E{match.group(1)}"
        return f"[{indexes[evidence_id]}]" if evidence_id in indexes else ""

    rendered = re.sub(r"\[E(\d+)\]", replace, answer)
    selected = []
    for evidence_id in order:
        citation = dict(by_id[evidence_id])
        citation["index"] = indexes[evidence_id]
        selected.append(citation)
    return rendered.strip(), selected


def _tool_observer(run_id: str, registry):
    executions: dict[str, tuple[str, float]] = {}

    async def observe(activity: ToolActivity) -> None:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            if not run or run.status in {"canceling", "canceled", "failed"}:
                return
            execution_id, started = executions.get(activity.call_id, ("", time.perf_counter()))
            execution = session.get(ToolExecution, execution_id) if execution_id else None
            if activity.phase == "started":
                display_name = activity.tool_name
                try:
                    spec = registry.get(activity.tool_name)
                    display_name = spec.display_name
                    params = spec.validate(activity.arguments)
                    fields = _field_dicts(spec.format_parameters(params))
                except ValueError:
                    fields = []
                execution = ToolExecution(
                    run_id=run_id,
                    step_id=None,
                    call_id=activity.call_id,
                    tool_name=activity.tool_name,
                    arguments_json=json.dumps(fields, ensure_ascii=False),
                )
                session.add(execution)
                session.flush()
                executions[activity.call_id] = (execution.id, started)
                run.current_activity = f"正在{display_name}"
                add_event(
                    session,
                    run_id,
                    "tool_started",
                    display_name,
                    status="running",
                    tool_execution_id=execution.id,
                    fields=fields,
                )
            elif activity.phase == "finished" and activity.invoked:
                if not execution:
                    return
                elapsed = int((time.perf_counter() - started) * 1000)
                fields = _field_dicts(activity.invoked.result.fields)
                execution.status = "succeeded"
                execution.result_json = json.dumps(
                    {
                        "display_name": activity.invoked.display_name,
                        "summary": activity.invoked.result.summary,
                        "fields": fields,
                    },
                    ensure_ascii=False,
                )
                execution.citations_json = json.dumps(
                    activity.invoked.result.citations, ensure_ascii=False
                )
                execution.elapsed_ms = elapsed
                execution.finished_at = utcnow()
                run.tool_calls_used += 1
                run.current_activity = activity.invoked.result.summary
                add_event(
                    session,
                    run_id,
                    "tool_finished",
                    activity.invoked.display_name,
                    detail=activity.invoked.result.summary,
                    tool_execution_id=execution.id,
                    fields=fields,
                    citations=activity.invoked.result.citations,
                )
            elif activity.phase == "failed":
                try:
                    display_name = registry.get(activity.tool_name).display_name
                except ValueError:
                    display_name = activity.tool_name
                if not execution:
                    execution = ToolExecution(
                        run_id=run_id,
                        call_id=activity.call_id,
                        tool_name=activity.tool_name,
                        arguments_json="[]",
                    )
                    session.add(execution)
                    session.flush()
                execution.status = "failed"
                execution.error = activity.error
                execution.elapsed_ms = int((time.perf_counter() - started) * 1000)
                execution.finished_at = utcnow()
                run.tool_calls_used += 1
                add_event(
                    session,
                    run_id,
                    "tool_finished",
                    display_name,
                    status="failed",
                    detail=activity.error,
                    tool_execution_id=execution.id,
                )
            session.commit()

    return observe


async def _conversation_history(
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


async def process_chat_run(run_id: str) -> None:
    registry = knowledge_registry()
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run or run.status != "queued":
            return
        conversation = session.get(Conversation, run.conversation_id)
        user_message = session.get(Message, run.user_message_id)
        assistant = session.get(Message, run.assistant_message_id)
        profile = session.get(ModelProfile, run.model_profile_id)
        if not conversation or not user_message or not assistant or not profile:
            raise RuntimeError("聊天运行缺少必要数据")
        conversation_id = conversation.id
        user_message_id = user_message.id
        user_content = user_message.content
        knowledge_base_id = conversation.knowledge_base_id
        folder_ids = json.loads(run.retrieval_folder_ids_json or "[]")
        run_mode = run.mode
        thinking_effort = run.thinking_effort
        profile_id = profile.id
    previous, summary, summary_usage = await _conversation_history(
        conversation_id, user_message_id, profile
    )
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id) if run else None
        if not run or not assistant or run.status != "queued":
            return
        fixed = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ]
        limits = context_limits(
            profile,
            "fact",
            run.thinking_effort,
            serialized_tokens(
                fixed + [{"role": "system", "content": json.dumps(registry.definitions())}]
            ),
        )
        history = pack_history(previous, limits.history_tokens).messages
        summary_message = (
            [{"role": "system", "content": f"此前对话摘要：{summary}"}] if summary else []
        )
        messages = [fixed[0], *summary_message, *history, fixed[1]]
        context = ToolContext(
            run_id=run.id,
            knowledge_base_id=knowledge_base_id,
            retrieval_folder_ids=folder_ids,
            model_profile_id=profile_id,
            mode=run_mode,
        )
        run.status = "running"
        run.stage = "chatting"
        run.started_at = run.started_at or utcnow()
        run.current_activity = "模型正在判断是否需要工具"
        assistant.status = "running"
        run.input_tokens += summary_usage.get("input_tokens", 0)
        run.output_tokens += summary_usage.get("output_tokens", 0)
        run.reasoning_tokens += summary_usage.get("reasoning_tokens", 0)
        add_event(session, run.id, "stage", "开始智能聊天", status="running")
        session.commit()

    loop = await run_tool_loop(
        ModelClient(profile),
        messages,
        ToolInvoker(registry),
        context,
        max_rounds=get_settings().chat_tool_max_rounds,
        max_tool_calls=get_settings().chat_tool_max_calls,
        max_output_tokens=limits.output_tokens,
        max_tool_result_tokens=limits.tool_tokens,
        thinking_effort=thinking_effort,
        observer=_tool_observer(run_id, registry),
    )
    answer, citations = _used_citations(loop.content, loop.citations)
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id) if run else None
        if not run or not assistant:
            return
        if run.status == "canceling":
            run.status = "canceled"
            run.stage = "canceled"
            run.current_activity = "已取消"
            run.finished_at = utcnow()
            assistant.status = "canceled"
            add_event(session, run.id, "done", "运行已取消", status="canceled")
            session.commit()
            return
        if run.status == "canceled":
            return
        run.status = "succeeded"
        run.stage = "done"
        run.current_activity = "回答完成"
        run.input_tokens += loop.input_tokens
        run.output_tokens += loop.output_tokens
        run.reasoning_tokens += loop.reasoning_tokens
        run.tool_calls_used = max(run.tool_calls_used, loop.tool_calls_used)
        run.finished_at = utcnow()
        assistant.content = answer
        assistant.citations_json = json.dumps(citations, ensure_ascii=False)
        assistant.status = "succeeded"
        assistant.error = None
        add_event(session, run.id, "answer", "回答已生成")
        add_event(session, run.id, "done", "智能聊天完成")
        session.commit()


async def process_conversation_run(run_id: str) -> None:
    try:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            mode = run.mode if run else None
        if mode == "chat":
            await process_chat_run(run_id)
        elif mode == "deep_research":
            from ..research.scheduler import process_research_run

            await process_research_run(run_id)
        else:
            return
    except Exception as exc:
        with SessionLocal() as session:
            run = session.get(ConversationRun, run_id)
            assistant = session.get(Message, run.assistant_message_id) if run else None
            if not run or run.status == "canceled":
                return
            if run.status == "canceling":
                run.status = "canceled"
                run.stage = "canceled"
                run.current_activity = "已取消"
                run.finished_at = utcnow()
                if assistant:
                    assistant.status = "canceled"
                add_event(session, run.id, "done", "运行已取消", status="canceled")
                session.commit()
                return
            run.status = "failed"
            run.stage = "failed"
            run.current_activity = "运行失败"
            run.error = str(exc)
            run.finished_at = utcnow()
            if assistant:
                assistant.status = "failed"
                assistant.error = str(exc)
            add_event(
                session,
                run.id,
                "error",
                "运行失败",
                status="failed",
                detail=str(exc),
            )
            session.commit()
