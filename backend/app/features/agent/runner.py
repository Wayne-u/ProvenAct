from __future__ import annotations

import json
import logging
import re
import time
from datetime import timezone

from openai import APIConnectionError, APIStatusError, APITimeoutError, RateLimitError
from sqlalchemy import func, select

from ...chunking import token_count, truncate_tokens
from ...config import get_settings
from ...database import SessionLocal
from ...model_budget import agent_decision_budget, agent_final_budget
from ...model_client import ModelClient
from ...models import ModelProfile, utcnow
from .models import AgentEvent, AgentTask, AgentToolExecution
from .prompts import SYSTEM_PROMPT, plan_prompt, task_prompt
from .tools import (
    ToolInputError,
    compact_tool_result,
    execute_tool,
    tool_definitions,
    without_reference_section,
)


logger = logging.getLogger("local_rag.agent")
if not logger.handlers:
    handler = logging.FileHandler(get_settings().log_dir / "agent.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def _parse_plan(content: str) -> list[str]:
    candidate = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
    try:
        value = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise RuntimeError("模型未按要求生成有效的研究计划") from exc
    if isinstance(value, dict):
        value = value.get("steps") or value.get("plan")
    if not isinstance(value, list) or not 3 <= len(value) <= 6:
        raise RuntimeError("研究计划必须包含 3 至 6 个步骤")
    plan = []
    for item in value:
        if isinstance(item, dict):
            item = item.get("step") or item.get("title") or item.get("description")
        if not isinstance(item, str) or len(item.strip()) < 8:
            raise RuntimeError("研究计划步骤必须是明确的文本")
        plan.append(item.strip())
    return plan


def add_event(session, task_id: str, event_type: str, summary: str, payload=None) -> None:
    sequence = (
        session.scalar(
            select(func.coalesce(func.max(AgentEvent.sequence), 0)).where(
                AgentEvent.task_id == task_id
            )
        )
        + 1
    )
    session.add(
        AgentEvent(
            task_id=task_id,
            sequence=sequence,
            event_type=event_type,
            summary=summary[:1000],
            payload_json=json.dumps(payload or {}, ensure_ascii=False, default=str),
        )
    )


def _elapsed_minutes(task: AgentTask) -> float:
    if not task.started_at:
        return 0
    started = task.started_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return (utcnow() - started).total_seconds() / 60


def _record_usage(task: AgentTask, usage: dict) -> None:
    task.input_tokens += usage.get("input_tokens", 0)
    task.output_tokens += usage.get("output_tokens", 0)


def _compact_agent_messages(
    messages: list[dict],
    task: AgentTask,
    profile: ModelProfile,
) -> list[dict]:
    budget = agent_decision_budget(profile.context_window)
    fixed = messages[:2]
    fixed_tokens = sum(token_count(json.dumps(item, ensure_ascii=False)) for item in fixed)
    evidence = json.loads(task.evidence_json or "[]")
    coverage: dict[str, list[str]] = {}
    for item in evidence:
        location = str(item.get("page") or item.get("section") or "未标注位置")
        coverage.setdefault(item.get("document_name") or "未知文档", []).append(location)
    coverage_table = "\n".join(
        f"- {name}: {len(locations)} 条证据；位置 {', '.join(dict.fromkeys(locations))}"
        for name, locations in coverage.items()
    )
    relevant = "\n".join(
        f"- {item.get('document_name')} | {item.get('page') or item.get('section')} | "
        f"{item.get('excerpt', '')}"
        for item in evidence[-12:]
    )
    input_limit = budget.evidence_tokens + budget.history_tokens
    summary_limit = max(0, min(budget.evidence_tokens, input_limit - fixed_tokens - 1_000))
    summary = {
        "role": "user",
        "content": truncate_tokens(
            "研究覆盖表：\n" + coverage_table + "\n\n当前相关证据：\n" + relevant,
            summary_limit,
        ),
    }
    tail = [
        item
        for item in messages[2:]
        if not str(item.get("content", "")).startswith("研究覆盖表：")
    ]
    user_starts = [index for index, item in enumerate(tail) if item.get("role") == "user"]
    segments = [
        tail[start : user_starts[index + 1] if index + 1 < len(user_starts) else len(tail)]
        for index, start in enumerate(user_starts)
    ][-3:]
    remaining = max(
        0,
        input_limit - fixed_tokens - token_count(summary["content"]),
    )
    recent_segments: list[list[dict]] = []
    for segment in reversed(segments):
        size = token_count(json.dumps(segment, ensure_ascii=False))
        if size > remaining:
            break
        recent_segments.append(segment)
        remaining -= size
    recent = [item for segment in reversed(recent_segments) for item in segment]
    return fixed + ([summary] if summary["content"] else []) + recent


async def _force_report(
    task: AgentTask, profile: ModelProfile
) -> tuple[str, list[dict], dict[str, int]]:
    raw_evidence = json.loads(task.evidence_json)
    evidence = []
    seen = set()
    for item in raw_evidence:
        key = (item.get("document_id"), item.get("page"), item.get("section"))
        if key not in seen:
            seen.add(key)
            evidence.append(item)
    evidence_text = "\n\n".join(
        f"[{index}] {item.get('document_name')} | page={item.get('page')} | "
        f"section={item.get('section')}\n{item.get('excerpt', '')}"
        for index, item in enumerate(evidence, start=1)
    )
    budget = agent_final_budget(profile.context_window)
    evidence_text = truncate_tokens(evidence_text, budget.evidence_tokens)
    plan = json.loads(task.plan_json or "[]")
    recent_tool_results = [
        item.get("content", "")
        for item in json.loads(task.messages_json or "[]")
        if item.get("role") == "tool"
    ][-3:]
    research_context = truncate_tokens(
        "计划：\n"
        + "\n".join(f"{index}. {step}" for index, step in enumerate(plan, 1))
        + "\n\n最近工具结果：\n"
        + "\n\n".join(recent_tool_results),
        budget.history_tokens,
    )
    prompt = (
        f"研究目标：{task.objective}\n\n"
        "根据以下已验证证据生成一份严格回答上述研究目标、有实质研究内容的最终 Markdown 报告。"
        "不得把目标替换成通用综述，不得添加证据之外的事实。"
        "结构包含综合结论、主题发现、比较、争议、研究空白、引用清单、未解决问题。"
        "先综合归纳再引用，不得只输出文献或引用清单；正文不少于 600 个中文字符。"
        "每个关键事实后必须使用与证据编号一致的 [1] 格式引用。\n\n"
        + research_context
        + "\n\n证据：\n"
        + evidence_text
    )
    report, usage = await ModelClient(profile).complete_with_usage(
        [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
        max_tokens=budget.output_tokens,
        thinking_enabled=False,
        thinking_effort="off",
    )
    _record_usage(task, usage)
    if usage.get("finish_reason") == "length":
        raise RuntimeError("模型输出达到 Agent 最终综合预算上限，报告未完整生成")
    if len(report.strip()) < 300:
        raise RuntimeError("模型未生成有效研究报告正文")
    citations = [
        {key: item.get(key) for key in ("document_id", "document_name", "page", "section")}
        for item in evidence
    ]
    if citations:
        references = "\n".join(
            f"[{index}] {item['document_name']}"
            + (f"，第 {item['page']} 页" if item.get("page") else "")
            for index, item in enumerate(citations, start=1)
        )
        report = without_reference_section(report) + "\n\n## 引用清单\n\n" + references
    usage["budget_type"] = budget.budget_type
    usage["evidence_limit"] = budget.evidence_tokens
    usage["history_limit"] = budget.history_tokens
    usage["output_limit"] = budget.output_tokens
    return report.strip(), citations, usage


async def process_agent_step(task_id: str) -> None:
    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        if not task or task.status not in {"queued", "running"}:
            return
        if not task.started_at:
            task.started_at = utcnow()
        task.status = "running"
        profile = session.get(ModelProfile, task.model_profile_id)
        if not profile or profile.kind != "chat":
            task.status = "failed"
            task.error = "Agent 对话模型配置无效"
            task.finished_at = utcnow()
            session.commit()
            return
        try:
            budget_exhausted = (
                task.tool_calls_used >= task.max_tool_calls
                or task.step_count >= task.max_steps
                or _elapsed_minutes(task) >= task.max_minutes
                or task.no_new_evidence_count >= 2
            )
            if budget_exhausted:
                task.current_step = "根据现有证据生成阶段性报告"
                session.commit()
                report, citations, usage = await _force_report(task, profile)
                task.report_markdown = report
                task.citations_json = json.dumps(citations, ensure_ascii=False)
                task.status = "succeeded"
                task.finished_at = utcnow()
                add_event(
                    session,
                    task.id,
                    "report",
                    "已根据现有证据生成阶段性报告",
                    {"usage": usage},
                )
                session.commit()
                return

            messages = json.loads(task.messages_json)
            if not messages:
                raw_plan, usage = await ModelClient(profile).complete_with_usage(
                    [
                        {
                            "role": "system",
                            "content": "你负责制定严格贴合用户目标的文献研究计划，只输出要求的 JSON。",
                        },
                        {"role": "user", "content": plan_prompt(task.objective)},
                    ],
                    max_tokens=800,
                    thinking_enabled=False,
                    thinking_effort="off",
                    response_format={"type": "json_object"},
                )
                _record_usage(task, usage)
                plan = _parse_plan(raw_plan)
                task.plan_json = json.dumps(plan, ensure_ascii=False)
                add_event(
                    session,
                    task.id,
                    "plan",
                    "研究计划已生成",
                    {
                        "plan": plan,
                        "usage": usage,
                        "budget_type": "agent_plan",
                        "output_limit": 800,
                    },
                )
                messages = [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": task_prompt(task.objective, task.max_tool_calls, task.max_steps)
                        + "\n已记录计划：\n"
                        + "\n".join(f"{index}. {item}" for index, item in enumerate(plan, 1)),
                    },
                ]
            task.current_step = f"执行研究步骤 {task.step_count + 1}"
            session.commit()
            messages = _compact_agent_messages(messages, task, profile)
            task.messages_json = json.dumps(messages, ensure_ascii=False)
            decision_budget = agent_decision_budget(profile.context_window)
            decision, usage = await ModelClient(profile).tool_decision_with_usage(
                messages,
                tool_definitions(),
                thinking_effort=task.thinking_effort,
                tool_choice="required",
            )
            _record_usage(task, usage)
            session.commit()
            session.refresh(task)
            if task.status == "canceling":
                task.status = "canceled"
                task.finished_at = utcnow()
                add_event(session, task.id, "status", "任务已取消")
                session.commit()
                return
            if task.status == "paused":
                session.commit()
                return
            if usage.get("finish_reason") == "length":
                raise RuntimeError("Agent 决策输出达到预算上限，工具调用未完整生成")

            tool_calls = decision.get("tool_calls") or []
            content = (decision.get("content") or "").strip()
            task.step_count += 1
            if not tool_calls:
                messages.append({"role": "assistant", "content": content})
                if content:
                    add_event(session, task.id, "note", content[:1000])
                messages.append(
                    {"role": "user", "content": "下一响应必须调用工具继续执行已记录的计划。"}
                )
                task.messages_json = json.dumps(messages, ensure_ascii=False)
                task.status = "queued"
                session.commit()
                return

            call = tool_calls[0]
            name = call["function"]["name"]
            arguments = json.loads(call["function"].get("arguments") or "{}")
            assistant_message = {
                "role": "assistant",
                "content": content,
                "tool_calls": [call],
            }
            if decision.get("reasoning_content"):
                assistant_message["reasoning_content"] = decision["reasoning_content"]
            messages.append(assistant_message)
            execution = AgentToolExecution(
                task_id=task.id,
                sequence=task.tool_calls_used + 1,
                tool_name=name,
                arguments_json=json.dumps(arguments, ensure_ascii=False),
            )
            session.add(execution)
            add_event(
                session,
                task.id,
                "tool_call",
                f"调用 {name}",
                {
                    "arguments": arguments,
                    "usage": usage,
                    "budget_type": decision_budget.budget_type,
                    "input_limit": (
                        decision_budget.evidence_tokens + decision_budget.history_tokens
                    ),
                    "output_limit": decision_budget.output_tokens,
                },
            )
            session.commit()
            started = time.perf_counter()
            try:
                result, citations = await execute_tool(session, task, name, arguments)
            except ToolInputError as exc:
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                message = str(exc)
                session.refresh(task)
                execution.status = "failed"
                execution.elapsed_ms = elapsed_ms
                execution.error = message
                execution.result_summary = message
                task.tool_calls_used += 1
                task.current_step = f"修正 {name} 的调用参数"
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": message + "。请按工具 Schema 修正参数后重新调用。",
                    }
                )
                task.messages_json = json.dumps(messages, ensure_ascii=False)
                task.status = "queued"
                add_event(
                    session,
                    task.id,
                    "tool_error",
                    f"{name} 参数无效，已要求模型修正",
                    {"message": message[:500]},
                )
                session.commit()
                return
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            session.refresh(task)
            requested_status = task.status
            execution.status = "succeeded"
            execution.elapsed_ms = elapsed_ms
            execution.result_summary = compact_tool_result(result, 2000)
            execution.citations_json = json.dumps(citations, ensure_ascii=False)
            task.tool_calls_used += 1
            existing = json.loads(task.evidence_json)
            keys = {
                (
                    item.get("document_id"),
                    item.get("page"),
                    item.get("section"),
                    item.get("excerpt"),
                )
                for item in existing
            }
            new_citations = [
                item
                for item in citations
                if (
                    item.get("document_id"),
                    item.get("page"),
                    item.get("section"),
                    item.get("excerpt"),
                )
                not in keys
            ]
            if name in {"search_knowledge_base", "search_document_text", "read_document_section"}:
                task.no_new_evidence_count = 0 if new_citations else task.no_new_evidence_count + 1
            existing.extend(new_citations)
            task.evidence_json = json.dumps(existing[:100], ensure_ascii=False)
            messages.append(
                {"role": "tool", "tool_call_id": call["id"], "content": compact_tool_result(result)}
            )
            messages.append(
                {
                    "role": "user",
                    "content": f"继续严格围绕唯一研究目标推进：{task.objective}",
                }
            )
            task.messages_json = json.dumps(messages, ensure_ascii=False)
            add_event(
                session,
                task.id,
                "tool_result",
                f"{name} 完成，获得 {len(new_citations)} 条新证据",
                {"elapsed_ms": elapsed_ms, "citations": citations[:8]},
            )
            if name == "finish_report":
                task.report_markdown = result["content"]
                task.citations_json = json.dumps(result["citations"], ensure_ascii=False)
                task.status = "succeeded"
                task.finished_at = utcnow()
                add_event(session, task.id, "report", "研究报告已完成")
            elif requested_status == "canceling":
                task.status = "canceled"
                task.current_step = "已取消"
                task.finished_at = utcnow()
                add_event(session, task.id, "status", "任务已取消")
            elif requested_status == "paused":
                task.status = "paused"
                task.current_step = "已暂停"
            else:
                task.status = "queued"
            session.commit()
        except Exception as exc:
            logger.exception("Agent task %s failed at step %s", task_id, task.step_count)
            task = session.get(AgentTask, task_id)
            task.status = "failed"
            task.error = str(exc)[:2000]
            task.failure_stage = "agent_step"
            task.locally_retryable = isinstance(
                exc, (APIConnectionError, APITimeoutError, RateLimitError)
            ) or (isinstance(exc, APIStatusError) and exc.status_code >= 500)
            task.finished_at = utcnow()
            add_event(session, task.id, "error", "Agent 步骤执行失败", {"message": str(exc)[:500]})
            session.commit()
