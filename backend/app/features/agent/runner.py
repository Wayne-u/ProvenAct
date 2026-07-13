from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import timezone
from typing import Any

from sqlalchemy import func, select

from ...chunking import token_count, truncate_tokens
from ...config import get_settings
from ...database import SessionLocal
from ...model_budget import ModelBudget, agent_decision_budget, agent_final_budget
from ...model_client import ModelClient
from ...models import ModelProfile, utcnow
from .models import AgentEvent, AgentResearchSubtask, AgentTask, AgentToolExecution
from .prompts import (
    GLOBAL_REVIEWER_PROMPT,
    RESEARCHER_PROMPT,
    REVIEWER_PROMPT,
    WRITER_PROMPT,
    plan_prompt,
    researcher_task_prompt,
)
from .tools import ToolInputError, compact_tool_result, execute_tool, tool_definitions, without_reference_section

logger = logging.getLogger("local_rag.agent")
if not logger.handlers:
    handler = logging.FileHandler(get_settings().log_dir / "agent.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

TERMINAL_SUBTASK_STATUSES = {"completed", "insufficient"}
RESEARCH_SUBTASK_STATUSES = {"ready", "retrying"}
LOCAL_RETRIEVAL_LOCK = asyncio.Lock()


def _json_object(content: str, error: str) -> dict[str, Any]:
    candidate = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
    try:
        value = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise RuntimeError(error) from exc
    if not isinstance(value, dict):
        raise RuntimeError(error)
    return value


def _parse_plan(content: str, max_steps: int = 6) -> list[dict[str, Any]]:
    value = _json_object(content, "模型未按要求生成有效的研究计划").get("steps")
    if not isinstance(value, list) or not 3 <= len(value) <= max_steps:
        raise RuntimeError(f"研究计划必须包含 3 至 {max_steps} 个步骤")
    steps: list[dict[str, Any]] = []
    for index, item in enumerate(value, 1):
        if not isinstance(item, dict):
            raise RuntimeError("研究计划步骤必须是结构化对象")
        key = item.get("key")
        title = item.get("title")
        criteria = item.get("acceptance_criteria")
        if key != f"step_{index}":
            raise RuntimeError("研究计划 key 必须按 step_1、step_2 顺序编号")
        if not isinstance(title, str) or len(title.strip()) < 4:
            raise RuntimeError("研究计划步骤标题必须明确")
        if not isinstance(criteria, str) or len(criteria.strip()) < 4:
            raise RuntimeError("研究计划步骤必须包含明确验收条件")
        steps.append(
            {
                "key": key,
                "title": title.strip(),
                "depends_on": [],
                "acceptance_criteria": criteria.strip(),
            }
        )
    return steps


def _parse_step_review(content: str) -> dict[str, Any]:
    value = _json_object(content, "Reviewer 未返回有效 JSON")
    verdict = value.get("verdict")
    if verdict not in {"pass", "needs_more_evidence"}:
        raise RuntimeError("Reviewer verdict 无效")
    missing = value.get("missing_evidence", [])
    if not isinstance(missing, list) or any(not isinstance(item, str) for item in missing):
        raise RuntimeError("Reviewer missing_evidence 无效")
    return {
        "verdict": verdict,
        "summary": str(value.get("summary") or "").strip()[:2000],
        "missing_evidence": [item.strip() for item in missing[:5] if item.strip()],
        "research_feedback": str(value.get("research_feedback") or "").strip()[:2000],
    }


def _parse_global_review(content: str) -> dict[str, Any]:
    value = _json_object(content, "Global Reviewer 未返回有效 JSON")
    verdict = value.get("verdict")
    if verdict not in {"pass", "needs_more_evidence"}:
        raise RuntimeError("Global Reviewer verdict 无效")
    raw_gaps = value.get("gaps", [])
    if not isinstance(raw_gaps, list):
        raise RuntimeError("Global Reviewer gaps 无效")
    gaps = []
    for item in raw_gaps[:3]:
        if not isinstance(item, dict):
            raise RuntimeError("Global Reviewer gap 必须是对象")
        step = str(item.get("step") or "").strip()
        reason = str(item.get("reason") or "").strip()
        if not step or not reason:
            raise RuntimeError("Global Reviewer gap 缺少明确步骤或原因")
        gaps.append({"step": step, "reason": reason})
    constraints = value.get("report_constraints", [])
    if not isinstance(constraints, list) or any(not isinstance(item, str) for item in constraints):
        raise RuntimeError("Global Reviewer report_constraints 无效")
    return {
        "verdict": verdict,
        "summary": str(value.get("summary") or "").strip()[:3000],
        "gaps": gaps,
        "report_constraints": [item.strip() for item in constraints[:8] if item.strip()],
    }


def add_event(session, task_id: str, event_type: str, summary: str, payload=None) -> None:
    sequence = session.scalar(
        select(func.coalesce(func.max(AgentEvent.sequence), 0)).where(AgentEvent.task_id == task_id)
    ) + 1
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


def _budget_exhausted(task: AgentTask) -> bool:
    return (
        task.tool_calls_used >= task.max_tool_calls
        or _elapsed_minutes(task) >= task.max_minutes
    )


def _evidence_key(item: dict[str, Any]) -> tuple[Any, ...]:
    return (
        item.get("document_id"),
        item.get("page"),
        item.get("section"),
        item.get("excerpt"),
    )


def _merge_evidence(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    indexes: dict[tuple[Any, ...], int] = {}
    for item in items:
        key = _evidence_key(item)
        if key in indexes:
            current = merged[indexes[key]]
            step_keys = list(dict.fromkeys(current.get("step_keys", []) + item.get("step_keys", [])))
            current["step_keys"] = step_keys
            continue
        indexes[key] = len(merged)
        merged.append(item)
    return merged[:150]


def _research_messages(task: AgentTask, subtask: AgentResearchSubtask) -> list[dict]:
    messages = json.loads(subtask.messages_json or "[]")
    if messages:
        return messages
    return [
        {"role": "system", "content": RESEARCHER_PROMPT},
        {
            "role": "user",
            "content": researcher_task_prompt(
                task.objective,
                subtask.title,
                subtask.acceptance_criteria,
            ),
        },
    ]


def _recent_research_turns(messages: list[dict], max_tool_turns: int = 2) -> list[dict]:
    groups: list[tuple[bool, list[dict]]] = []
    index = 2
    while index < len(messages):
        message = messages[index]
        calls = message.get("tool_calls") or []
        if message.get("role") == "assistant" and calls:
            expected_ids = {call.get("id") for call in calls if call.get("id")}
            cursor = index + 1
            results = []
            while cursor < len(messages) and messages[cursor].get("role") == "tool":
                results.append(messages[cursor])
                cursor += 1
            result_ids = {item.get("tool_call_id") for item in results}
            if (
                expected_ids
                and len(expected_ids) == len(calls) == len(results)
                and expected_ids == result_ids
            ):
                group = [message, *results]
                if cursor < len(messages) and messages[cursor].get("role") == "user":
                    content = messages[cursor].get("content") or ""
                    if content.startswith(("继续当前步骤", "修正工具参数")):
                        group.append(messages[cursor])
                        cursor += 1
                groups.append((True, group))
            index = cursor
            continue
        if message.get("role") == "tool":
            index += 1
            continue
        content = message.get("content") or ""
        if not (message.get("role") == "user" and content.startswith("当前步骤证据：")):
            groups.append((False, [message]))
        index += 1

    tool_indexes = [index for index, (is_tool, _group) in enumerate(groups) if is_tool]
    start = tool_indexes[-max_tool_turns] if len(tool_indexes) >= max_tool_turns else 0
    return [message for _is_tool, group in groups[start:] for message in group]


def _compact_research_messages(
    messages: list[dict], evidence: list[dict], budget: ModelBudget
) -> list[dict]:
    fixed = messages[:2]
    fixed_tokens = token_count(json.dumps(fixed, ensure_ascii=False))
    evidence_text = "\n".join(
        f"- document_id={item.get('document_id')} | {item.get('document_name')} | "
        f"{item.get('page') or item.get('section')} | "
        f"{item.get('excerpt', '')}"
        for item in evidence
    )
    summary_limit = max(0, budget.evidence_tokens - fixed_tokens)
    summary = {
        "role": "user",
        "content": truncate_tokens("当前步骤证据：\n" + evidence_text, summary_limit),
    }
    tail = _recent_research_turns(messages)
    return fixed + ([summary] if evidence_text else []) + tail


def _branch_tool_limit(session, task: AgentTask, subtask: AgentResearchSubtask) -> int:
    initial_count = session.scalar(
        select(func.count())
        .select_from(AgentResearchSubtask)
        .where(
            AgentResearchSubtask.task_id == task.id,
            AgentResearchSubtask.supplemental.is_(False),
        )
    ) or 1
    initial_limit = max(3, min(8, task.max_tool_calls // (initial_count * 2)))
    extension = max(2, initial_limit // 2) if subtask.review_round else 0
    return initial_limit + extension


def _queue_step_review(subtask: AgentResearchSubtask, summary: str) -> None:
    subtask.result_json = json.dumps(
        {"outcome": "review_required", "summary": summary},
        ensure_ascii=False,
    )
    subtask.status = "reviewing"
    subtask.current_activity = "等待 Step Reviewer"


def _assistant_tool_message(decision: dict[str, Any], call: dict[str, Any]) -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant",
        "content": decision.get("content") or "",
        "tool_calls": [call],
    }
    if decision.get("reasoning_content"):
        message["reasoning_content"] = decision["reasoning_content"]
    return message


def _cancel_after_inflight(session, task: AgentTask) -> bool:
    if task.status != "canceling":
        return False
    task.status = "canceled"
    task.current_step = "已取消"
    task.finished_at = utcnow()
    add_event(session, task.id, "status", "在途 Agent 完成后任务已取消")
    return True


async def _execute_research_tool(session, task, name: str, arguments: dict[str, Any]):
    if name == "search_knowledge_base":
        async with LOCAL_RETRIEVAL_LOCK:
            return await execute_tool(session, task, name, arguments)
    return await execute_tool(session, task, name, arguments)


async def _create_plan(task_id: str) -> None:
    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        profile = session.get(ModelProfile, task.model_profile_id)
        objective = task.objective
        max_tool_calls = task.max_tool_calls
        task.current_step = "Planner 正在拆分研究任务"
        session.commit()

    raw, usage = await ModelClient(profile).complete_with_usage(
        [
            {"role": "system", "content": "你是研究 Planner，只输出指定 JSON。"},
            {
                "role": "user",
                "content": plan_prompt(objective, max_tool_calls, utcnow().date().isoformat()),
            },
        ],
        max_tokens=1200,
        thinking_enabled=False,
        thinking_effort="off",
        response_format={"type": "json_object"},
    )
    steps = _parse_plan(raw, max(3, min(6, max_tool_calls // 3)))
    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        task.input_tokens += usage.get("input_tokens", 0)
        task.output_tokens += usage.get("output_tokens", 0)
        if _cancel_after_inflight(session, task):
            session.commit()
            return
        task.plan_json = json.dumps([item["title"] for item in steps], ensure_ascii=False)
        for position, item in enumerate(steps, 1):
            session.add(
                AgentResearchSubtask(
                    task_id=task.id,
                    step_key=item["key"],
                    position=position,
                    title=item["title"],
                    depends_on_json=json.dumps(item["depends_on"], ensure_ascii=False),
                    acceptance_criteria=item["acceptance_criteria"],
                    status="ready",
                    current_activity="等待并行调度",
                )
            )
        task.stage = "researching"
        task.current_step = "等待并行研究"
        if task.status == "running":
            task.status = "queued"
        add_event(session, task.id, "plan", "研究计划已生成", {"steps": steps, "usage": usage})
        session.commit()


def _reserve_actions(task_id: str) -> list[tuple[str, str, int | None]]:
    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        subtasks = list(
            session.scalars(
                select(AgentResearchSubtask)
                .where(AgentResearchSubtask.task_id == task.id)
                .order_by(AgentResearchSubtask.position)
            )
        )
        for item in subtasks:
            if item.status in {"pending", "researching"}:
                item.status = "ready"
                item.current_activity = "等待并行调度"
            elif item.status == "reviewing_active":
                item.status = "reviewing"
                item.current_activity = "等待 Step Reviewer"

        candidates = [
            item
            for item in subtasks
            if item.status in RESEARCH_SUBTASK_STATUSES or item.status == "reviewing"
        ]
        if not candidates:
            return []
        candidates.sort(
            key=lambda item: (
                item.status != "reviewing",
                item.tool_calls_used,
                item.position,
            )
        )
        remaining_tools = max(0, task.max_tool_calls - task.tool_calls_used)
        research_slots = remaining_tools
        actions: list[tuple[str, str, int | None]] = []
        for item in candidates:
            if len(actions) >= task.max_parallel_agents:
                break
            if item.status == "reviewing":
                item.status = "reviewing_active"
                item.current_activity = "Step Reviewer 正在评审"
                actions.append(("review", item.id, None))
            elif research_slots > 0:
                if item.tool_calls_used >= _branch_tool_limit(session, task, item):
                    _queue_step_review(
                        item,
                        f"单分支研究配额已用完，提交现有 {len(json.loads(item.evidence_json))} 条证据评审",
                    )
                    item.status = "reviewing_active"
                    item.current_activity = "Step Reviewer 正在评审"
                    actions.append(("review", item.id, None))
                    continue
                task.tool_calls_used += 1
                item.tool_calls_used += 1
                item.status = "researching"
                item.current_activity = "Researcher 正在调用工具"
                actions.append(("research", item.id, task.tool_calls_used))
                research_slots -= 1
        task.current_step = f"并行执行 {len(actions)} 个 Agent 动作"
        if actions:
            add_event(
                session,
                task.id,
                "parallel_dispatch",
                f"已派发 {len(actions)} 个 Agent 动作",
                {
                    "actions": [
                        {"kind": kind, "subtask_id": subtask_id}
                        for kind, subtask_id, _sequence in actions
                    ],
                    "parallel_limit": task.max_parallel_agents,
                },
            )
        session.commit()
        return actions


async def _research_once(subtask_id: str, sequence: int) -> dict[str, Any]:
    with SessionLocal() as session:
        subtask = session.get(AgentResearchSubtask, subtask_id)
        task = session.get(AgentTask, subtask.task_id)
        profile = session.get(ModelProfile, task.model_profile_id)
        task_id = task.id
        thinking_effort = task.thinking_effort
        evidence = json.loads(subtask.evidence_json or "[]")
        branch_limit = _branch_tool_limit(session, task, subtask)
        budget = agent_decision_budget(
            profile.context_window,
            thinking_effort != "off",
        )
        messages = _compact_research_messages(
            _research_messages(task, subtask), evidence, budget
        )
        decision_messages = messages + [
            {
                "role": "user",
                "content": (
                    f"当前分支已使用 {subtask.tool_calls_used}/{branch_limit} 次工具动作。"
                    "可以提前提交；本次达到上限时将由控制器强制送审。"
                ),
            }
        ]

    decision, usage = await ModelClient(profile).tool_decision_with_usage(
        decision_messages,
        tool_definitions(),
        thinking_effort=thinking_effort,
        tool_choice="required",
        max_tokens=budget.output_tokens,
    )
    calls = decision.get("tool_calls") or []
    if not calls:
        raise RuntimeError("Researcher 未按要求调用工具")
    call = calls[0]
    name = call["function"]["name"]
    try:
        arguments = json.loads(call["function"].get("arguments") or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError("Researcher 工具参数不是有效 JSON") from exc

    with SessionLocal() as session:
        execution = AgentToolExecution(
            task_id=task_id,
            subtask_id=subtask_id,
            sequence=sequence,
            tool_name=name,
            arguments_json=json.dumps(arguments, ensure_ascii=False),
        )
        session.add(execution)
        session.commit()
        execution_id = execution.id

    started = time.perf_counter()
    try:
        with SessionLocal() as session:
            task = session.get(AgentTask, task_id)
            result, citations = await _execute_research_tool(session, task, name, arguments)
        if name == "complete_research_step" and result["outcome"] == "completed" and not evidence:
            raise ToolInputError("当前步骤尚无证据，不能标记为 completed")
    except ToolInputError as exc:
        with SessionLocal() as session:
            subtask = session.get(AgentResearchSubtask, subtask_id)
            execution = session.get(AgentToolExecution, execution_id)
            execution.status = "failed"
            execution.error = str(exc)
            execution.result_summary = str(exc)
            execution.elapsed_ms = int((time.perf_counter() - started) * 1000)
            messages.extend(
                [
                    _assistant_tool_message(decision, call),
                    {"role": "tool", "tool_call_id": call["id"], "content": str(exc)},
                    {"role": "user", "content": "修正工具参数后继续当前研究步骤。"},
                ]
            )
            subtask.messages_json = json.dumps(messages, ensure_ascii=False)
            subtask.input_tokens += usage.get("input_tokens", 0)
            subtask.output_tokens += usage.get("output_tokens", 0)
            task = session.get(AgentTask, subtask.task_id)
            if subtask.tool_calls_used >= _branch_tool_limit(session, task, subtask):
                _queue_step_review(subtask, "单分支研究配额已用完，提交现有证据评审")
            else:
                subtask.status = "ready"
                subtask.current_activity = "等待 Researcher 修正工具调用"
            title = subtask.title
            session.commit()
        return {
            "event_type": "tool_error",
            "summary": f"{title}：{name} 参数无效",
            "payload": {"subtask_id": subtask_id, "message": str(exc)[:500]},
            "usage": usage,
        }
    except Exception as exc:
        with SessionLocal() as session:
            execution = session.get(AgentToolExecution, execution_id)
            execution.status = "failed"
            execution.error = str(exc)[:2000]
            execution.result_summary = str(exc)[:2000]
            execution.elapsed_ms = int((time.perf_counter() - started) * 1000)
            session.commit()
        raise

    with SessionLocal() as session:
        subtask = session.get(AgentResearchSubtask, subtask_id)
        execution = session.get(AgentToolExecution, execution_id)
        evidence = json.loads(subtask.evidence_json or "[]")
        subtask.input_tokens += usage.get("input_tokens", 0)
        subtask.output_tokens += usage.get("output_tokens", 0)
        execution.status = "succeeded"
        execution.elapsed_ms = int((time.perf_counter() - started) * 1000)
        execution.result_summary = compact_tool_result(result, 2000)
        execution.citations_json = json.dumps(citations, ensure_ascii=False)
        tagged = [{**item, "step_keys": [subtask.step_key]} for item in citations]
        before = len(evidence)
        evidence = _merge_evidence(evidence + tagged)
        added = len(evidence) - before
        if name in {"search_knowledge_base", "search_document_text", "read_document_section"}:
            subtask.no_new_evidence_count = 0 if added else subtask.no_new_evidence_count + 1
        messages.extend(
            [
                _assistant_tool_message(decision, call),
                {"role": "tool", "tool_call_id": call["id"], "content": compact_tool_result(result, 6000)},
                {"role": "user", "content": "继续当前步骤；证据充分后提交步骤结果。"},
            ]
        )
        subtask.messages_json = json.dumps(messages, ensure_ascii=False)
        subtask.evidence_json = json.dumps(evidence, ensure_ascii=False)
        if name == "complete_research_step":
            _queue_step_review(subtask, result["summary"])
        elif subtask.no_new_evidence_count >= 2:
            _queue_step_review(subtask, "连续两次检索未获得新证据")
        elif subtask.tool_calls_used >= _branch_tool_limit(session, task, subtask):
            _queue_step_review(
                subtask,
                f"单分支研究配额已用完，提交现有 {len(evidence)} 条证据评审",
            )
        else:
            subtask.status = "ready"
            subtask.current_activity = f"{name} 完成，获得 {added} 条新证据"
        session.commit()
        return {
            "event_type": "tool_result",
            "summary": f"{subtask.title}：{name} 完成",
            "payload": {
                "subtask_id": subtask.id,
                "tool_name": name,
                "new_evidence": added,
                "citations": citations[:8],
            },
            "usage": usage,
        }


async def _review_subtask(subtask_id: str) -> dict[str, Any]:
    with SessionLocal() as session:
        subtask = session.get(AgentResearchSubtask, subtask_id)
        task = session.get(AgentTask, subtask.task_id)
        profile = session.get(ModelProfile, task.model_profile_id)
        evidence = json.loads(subtask.evidence_json or "[]")
        evidence_text = "\n".join(
            f"- {item.get('document_name')} | {item.get('page') or item.get('section')} | "
            f"{item.get('excerpt', '')}"
            for item in evidence
        )
        prompt = (
            f"当前日期：{utcnow().date().isoformat()}\n"
            f"总体目标：{task.objective}\n"
            f"研究步骤：{subtask.title}\n"
            f"验收条件：{subtask.acceptance_criteria}\n"
            f"Researcher 提交：{subtask.result_json}\n\n"
            f"证据：\n{truncate_tokens(evidence_text, agent_decision_budget(profile.context_window).evidence_tokens)}\n\n"
            '只输出 JSON：{"verdict":"pass|needs_more_evidence","summary":"结论",'
            '"missing_evidence":["缺口"],"research_feedback":"补证指令"}'
        )

    raw, usage = await ModelClient(profile).complete_with_usage(
        [{"role": "system", "content": REVIEWER_PROMPT}, {"role": "user", "content": prompt}],
        max_tokens=900,
        thinking_enabled=False,
        thinking_effort="off",
        response_format={"type": "json_object"},
    )
    review = _parse_step_review(raw)
    with SessionLocal() as session:
        subtask = session.get(AgentResearchSubtask, subtask_id)
        subtask.input_tokens += usage.get("input_tokens", 0)
        subtask.output_tokens += usage.get("output_tokens", 0)
        subtask.review_round += 1
        subtask.review_json = json.dumps(review, ensure_ascii=False)
        if review["verdict"] == "pass":
            subtask.status = "completed"
            subtask.current_activity = "步骤已通过评审"
            subtask.finished_at = utcnow()
        elif subtask.review_round == 1 and not _budget_exhausted(task):
            subtask.status = "retrying"
            subtask.no_new_evidence_count = 0
            messages = json.loads(subtask.messages_json or "[]")
            messages.append(
                {
                    "role": "user",
                    "content": "Step Reviewer 要求补证：" + review["research_feedback"],
                }
            )
            subtask.messages_json = json.dumps(messages, ensure_ascii=False)
            subtask.current_activity = "根据 Reviewer 反馈补证"
        else:
            subtask.status = "insufficient"
            subtask.current_activity = "步骤证据不足"
            subtask.finished_at = utcnow()
        session.commit()
        return {
            "event_type": "step_review",
            "summary": f"{subtask.title}：{'通过评审' if review['verdict'] == 'pass' else '需要补证'}",
            "payload": {
                "subtask_id": subtask.id,
                "round": subtask.review_round,
                **review,
            },
            "usage": usage,
        }


def _aggregate_parent(session, task: AgentTask) -> list[AgentResearchSubtask]:
    subtasks = list(
        session.scalars(
            select(AgentResearchSubtask)
            .where(AgentResearchSubtask.task_id == task.id)
            .order_by(AgentResearchSubtask.position)
        )
    )
    evidence = []
    for item in subtasks:
        if item.status in TERMINAL_SUBTASK_STATUSES:
            evidence.extend(json.loads(item.evidence_json or "[]"))
    task.evidence_json = json.dumps(_merge_evidence(evidence), ensure_ascii=False)
    return subtasks


def _reconcile_research(task_id: str, action_results: list[Any], actions) -> None:
    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        cancel_requested = task.status == "canceling"
        for action, result in zip(actions, action_results):
            kind, subtask_id, _sequence = action
            if isinstance(result, Exception):
                subtask = session.get(AgentResearchSubtask, subtask_id)
                subtask.status = "failed"
                subtask.error = str(result)[:2000]
                subtask.current_activity = f"{kind} 失败"
                if not cancel_requested:
                    task.status = "failed"
                    task.error = str(result)[:2000]
                    task.finished_at = utcnow()
                add_event(
                    session,
                    task.id,
                    "error",
                    f"{subtask.title} 执行失败",
                    {"subtask_id": subtask.id, "message": str(result)[:500]},
                )
                continue
            usage = result.get("usage", {})
            task.input_tokens += usage.get("input_tokens", 0)
            task.output_tokens += usage.get("output_tokens", 0)
            add_event(session, task.id, result["event_type"], result["summary"], result["payload"])

        subtasks = _aggregate_parent(session, task)
        if task.status == "failed":
            session.commit()
            return
        if task.status == "canceling":
            task.status = "canceled"
            task.current_step = "已取消"
            task.finished_at = utcnow()
            session.commit()
            return
        if task.status == "paused":
            session.commit()
            return
        if _budget_exhausted(task):
            for item in subtasks:
                if item.status in TERMINAL_SUBTASK_STATUSES or item.status == "failed":
                    continue
                evidence = json.loads(item.evidence_json or "[]")
                if item.status in {"reviewing", "reviewing_active"}:
                    item.status = "reviewing"
                    item.current_activity = "等待 Step Reviewer"
                elif evidence:
                    _queue_step_review(
                        item,
                        f"全局检索预算已用完，提交现有 {len(evidence)} 条证据评审",
                    )
                else:
                    item.status = "insufficient"
                    item.result_json = json.dumps(
                        {"outcome": "insufficient", "summary": "检索预算用完前未获得证据"},
                        ensure_ascii=False,
                    )
                    item.current_activity = "无证据可供评审"
                    item.finished_at = utcnow()
            subtasks = _aggregate_parent(session, task)
        if subtasks and all(item.status in TERMINAL_SUBTASK_STATUSES for item in subtasks):
            task.stage = "global_review"
            task.current_step = "等待 Global Reviewer"
        else:
            task.current_step = "等待下一轮并行研究"
        task.status = "queued"
        session.commit()


async def _run_research_cycle(task_id: str) -> None:
    actions = _reserve_actions(task_id)
    if not actions:
        _reconcile_research(task_id, [], [])
        return
    coroutines = [
        _review_subtask(subtask_id)
        if kind == "review"
        else _research_once(subtask_id, int(sequence))
        for kind, subtask_id, sequence in actions
    ]
    results = await asyncio.gather(*coroutines, return_exceptions=True)
    _reconcile_research(task_id, results, actions)


def _global_review_context(task: AgentTask, subtasks: list[AgentResearchSubtask]) -> str:
    coverage = "\n".join(
        f"- {item.step_key} | {item.status} | {item.title} | "
        f"{json.loads(item.result_json or '{}').get('summary', '')}"
        for item in subtasks
    )
    evidence = json.loads(task.evidence_json or "[]")
    evidence_text = "\n".join(
        f"- {item.get('document_name')} | {item.get('page') or item.get('section')} | "
        f"{item.get('excerpt', '')}"
        for item in evidence
    )
    return f"步骤覆盖：\n{coverage}\n\n证据：\n{evidence_text}"


async def _run_global_review(task_id: str) -> None:
    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        profile = session.get(ModelProfile, task.model_profile_id)
        objective = task.objective
        subtasks = list(
            session.scalars(
                select(AgentResearchSubtask)
                .where(AgentResearchSubtask.task_id == task.id)
                .order_by(AgentResearchSubtask.position)
            )
        )
        task.current_step = "Global Reviewer 正在检查整体覆盖"
        session.commit()
        context = truncate_tokens(
            _global_review_context(task, subtasks),
            agent_final_budget(profile.context_window).evidence_tokens,
        )
        prompt = (
            f"研究目标：{objective}\n\n{context}\n\n"
            '只输出 JSON：{"verdict":"pass|needs_more_evidence","summary":"结论",'
            '"gaps":[{"step":"补证步骤","reason":"缺口原因"}],'
            '"report_constraints":["报告必须披露的限制"]}'
        )

    raw, usage = await ModelClient(profile).complete_with_usage(
        [
            {"role": "system", "content": GLOBAL_REVIEWER_PROMPT},
            {"role": "user", "content": prompt},
        ],
        max_tokens=1200,
        thinking_enabled=False,
        thinking_effort="off",
        response_format={"type": "json_object"},
    )
    review = _parse_global_review(raw)
    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        subtasks = list(
            session.scalars(
                select(AgentResearchSubtask)
                .where(AgentResearchSubtask.task_id == task.id)
                .order_by(AgentResearchSubtask.position)
            )
        )
        task.input_tokens += usage.get("input_tokens", 0)
        task.output_tokens += usage.get("output_tokens", 0)
        if _cancel_after_inflight(session, task):
            session.commit()
            return
        task.review_round += 1
        task.review_json = json.dumps(review, ensure_ascii=False)
        can_supplement = (
            review["verdict"] == "needs_more_evidence"
            and task.review_round == 1
            and review["gaps"]
            and not _budget_exhausted(task)
        )
        if can_supplement:
            position = max((item.position for item in subtasks), default=0)
            plan = json.loads(task.plan_json or "[]")
            primary_steps = {
                item.step_key: item for item in subtasks if not item.supplemental
            }
            for offset, gap in enumerate(review["gaps"], 1):
                source_step = primary_steps.get(gap["step"])
                title = source_step.title if source_step else gap["step"]
                session.add(
                    AgentResearchSubtask(
                        task_id=task.id,
                        step_key=f"supplement_{offset}",
                        position=position + offset,
                        title=title,
                        acceptance_criteria=gap["reason"],
                        supplemental=True,
                    )
                )
                plan.append(title)
            task.plan_json = json.dumps(plan, ensure_ascii=False)
            task.stage = "supplementing"
            task.current_step = "等待并行补证"
            event_type = "supplement_requested"
            summary = f"Global Reviewer 请求 {len(review['gaps'])} 个补证步骤"
        else:
            task.stage = "writing"
            task.current_step = "等待 Writer"
            event_type = "global_review"
            summary = "Global Reviewer 已完成整体评审"
        add_event(
            session,
            task.id,
            event_type,
            summary,
            {"round": task.review_round, **review, "usage": usage},
        )
        if task.status == "running":
            task.status = "queued"
        session.commit()


def _finalize_report_citations(
    report: str,
    evidence: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    body = without_reference_section(report)
    citations: list[dict[str, Any]] = []
    source_numbers: dict[tuple[Any, ...], int] = {}

    def replace_marker(match: re.Match[str]) -> str:
        numbers: list[int] = []
        for value in re.findall(r"\d+", match.group(1)):
            evidence_index = int(value) - 1
            if not 0 <= evidence_index < len(evidence):
                continue
            item = evidence[evidence_index]
            source_key = (
                item.get("document_id"),
                item.get("page"),
                item.get("section"),
            )
            number = source_numbers.get(source_key)
            if number is None:
                citations.append(
                    {
                        key: item.get(key)
                        for key in ("document_id", "document_name", "page", "section")
                    }
                )
                number = len(citations)
                source_numbers[source_key] = number
            if number not in numbers:
                numbers.append(number)
        return f"[{', '.join(map(str, numbers))}]" if numbers else ""

    body = re.sub(r"\[([\d\s,，、;；]+)\]", replace_marker, body).strip()
    if citations:
        references = "\n".join(
            f"[{index}] {item['document_name']}"
            + (f"，第 {item['page']} 页" if item.get("page") else "")
            for index, item in enumerate(citations, 1)
        )
        body += "\n\n## 引用清单\n\n" + references
    return body, citations


async def _write_report(task_id: str) -> None:
    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        profile = session.get(ModelProfile, task.model_profile_id)
        objective = task.objective
        plan_json = task.plan_json
        evidence = _merge_evidence(json.loads(task.evidence_json or "[]"))
        budget = agent_final_budget(profile.context_window)
        evidence_text = "\n\n".join(
            f"[{index}] {item.get('document_name')} | page={item.get('page')} | "
            f"section={item.get('section')}\n{item.get('excerpt', '')}"
            for index, item in enumerate(evidence, 1)
        )
        evidence_text = truncate_tokens(evidence_text, budget.evidence_tokens)
        review = json.loads(task.review_json or "{}")
        task.current_step = "Writer 正在生成最终报告"
        session.commit()
        prompt = (
            f"研究目标：{objective}\n"
            f"研究计划：{plan_json}\n"
            f"Global Reviewer：{json.dumps(review, ensure_ascii=False)}\n\n"
            "生成严格回答目标的 Markdown 报告，包含综合结论、主题发现、比较、争议、"
            "研究空白、未解决问题。先综合归纳再引用，正文不少于 600 个中文字符。"
            "证据不足时明确说明，不得为了篇幅补充证据外内容。\n\n"
            f"证据：\n{evidence_text or '无可用证据'}"
        )

    report, usage = await ModelClient(profile).complete_with_usage(
        [{"role": "system", "content": WRITER_PROMPT}, {"role": "user", "content": prompt}],
        max_tokens=budget.output_tokens,
        thinking_enabled=False,
        thinking_effort="off",
    )
    if usage.get("finish_reason") == "length":
        raise RuntimeError("Writer 输出达到预算上限，报告未完整生成")
    if len(report.strip()) < 300:
        raise RuntimeError("Writer 未生成有效研究报告正文")
    report, citations = _finalize_report_citations(report, evidence)
    if evidence and not citations:
        raise RuntimeError("Writer 未在正文中提供有效引用")

    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        task.input_tokens += usage.get("input_tokens", 0)
        task.output_tokens += usage.get("output_tokens", 0)
        if _cancel_after_inflight(session, task):
            session.commit()
            return
        task.report_markdown = report.strip()
        task.citations_json = json.dumps(citations, ensure_ascii=False)
        task.stage = "done"
        task.status = "succeeded"
        has_gaps = review.get("verdict") == "needs_more_evidence"
        task.current_step = "研究报告已完成（含证据缺口）" if has_gaps else "研究报告已完成"
        task.finished_at = utcnow()
        add_event(
            session,
            task.id,
            "report",
            task.current_step,
            {"usage": usage},
        )
        session.commit()


def _mark_running(task_id: str) -> tuple[str, str]:
    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        if not task or task.status not in {"queued", "running"}:
            return "", ""
        profile = session.get(ModelProfile, task.model_profile_id)
        if not profile or profile.kind != "chat":
            raise RuntimeError("Agent 对话模型配置无效")
        if not task.started_at:
            task.started_at = utcnow()
        if ModelClient(profile).provider.is_local:
            task.max_parallel_agents = 1
        task.status = "running"
        session.commit()
        return task.stage, task.model_profile_id


def _fail_task(task_id: str, exc: Exception) -> None:
    with SessionLocal() as session:
        task = session.get(AgentTask, task_id)
        if not task:
            return
        if task.status in {"canceling", "canceled"}:
            if task.status == "canceling":
                task.status = "canceled"
                task.current_step = "已取消"
                task.finished_at = utcnow()
                session.commit()
            return
        task.status = "failed"
        task.error = str(exc)[:2000]
        task.finished_at = utcnow()
        add_event(session, task.id, "error", f"{task.stage} 阶段失败", {"message": str(exc)[:500]})
        session.commit()


async def process_agent_step(task_id: str) -> None:
    try:
        stage, _profile_id = _mark_running(task_id)
        if not stage:
            return
        if stage == "planning":
            await _create_plan(task_id)
        elif stage in {"researching", "supplementing"}:
            await _run_research_cycle(task_id)
        elif stage == "global_review":
            await _run_global_review(task_id)
        elif stage == "writing":
            await _write_report(task_id)
        else:
            raise RuntimeError(f"未知 Agent 阶段：{stage}")
    except Exception as exc:
        logger.exception("Agent task %s failed", task_id)
        _fail_task(task_id, exc)
