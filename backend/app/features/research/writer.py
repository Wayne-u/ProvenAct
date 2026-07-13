from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select

from ...chunking import token_count, truncate_tokens
from ...config import get_settings
from ...database import SessionLocal
from ...model_client import ModelClient
from ...models import Message, ModelProfile, utcnow
from ...runtime.context import context_limits, serialized_tokens
from ..chat.models import ConversationRun, ResearchStep
from ..chat.service import add_event


WRITER_PROMPT = """你是研究团队的 Report Writer，只能根据给定的研究证据和评审结论写报告。
不得添加证据外事实。每个关键事实后使用与证据编号一致的 [1] 或 [1, 2] 引用。
明确区分文献原文、多来源综合推断和证据缺口。不要输出隐藏思维过程。
"""


def _evidence_key(item: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(item.get("document_id") or ""),
        str(item.get("chunk_id") or ""),
        str(item.get("locator") or item.get("page") or item.get("section") or ""),
    )


def _collect_evidence(steps: list[ResearchStep]) -> list[dict[str, Any]]:
    evidence: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for step in steps:
        for item in json.loads(step.evidence_json or "[]"):
            key = _evidence_key(item)
            if key in seen:
                continue
            seen.add(key)
            evidence.append(item)
    return evidence


def _evidence_context(
    evidence: list[dict[str, Any]], token_budget: int
) -> tuple[str, list[dict[str, Any]]]:
    blocks: list[str] = []
    included: list[dict[str, Any]] = []
    used = 0
    for item in evidence:
        index = len(included) + 1
        block = (
            f"[{index}] {item.get('document_name')} | page={item.get('page')} | "
            f"section={item.get('section') or item.get('locator')}\n"
            f"{item.get('excerpt', '')}"
        )
        size = token_count(block)
        if used + size > token_budget:
            break
        used += size
        included.append(item)
        blocks.append(block)
    return "\n\n".join(blocks), included


def finalize_citations(
    report: str, evidence: list[dict[str, Any]]
) -> tuple[str, list[dict[str, Any]]]:
    body = re.split(r"\n#{1,3}\s*(?:引用清单|参考文献|References)\s*\n", report, 1)[0]
    citations: list[dict[str, Any]] = []
    source_numbers: dict[tuple[str, str, str], int] = {}

    def replace(match: re.Match[str]) -> str:
        rendered: list[int] = []
        for value in re.findall(r"\d+", match.group(1)):
            index = int(value) - 1
            if not 0 <= index < len(evidence):
                continue
            item = evidence[index]
            source = (
                str(item.get("document_id") or ""),
                str(item.get("page") or ""),
                str(item.get("section") or item.get("locator") or ""),
            )
            citation_number = source_numbers.get(source)
            if citation_number is None:
                citation_number = len(citations) + 1
                source_numbers[source] = citation_number
                citation = dict(item)
                citation["index"] = citation_number
                citations.append(citation)
            if citation_number not in rendered:
                rendered.append(citation_number)
        return f"[{', '.join(map(str, rendered))}]" if rendered else ""

    body = re.sub(r"\[([\d\s,，、;；]+)\]", replace, body).strip()
    if citations:
        references = "\n".join(
            f"[{item['index']}] {item.get('document_name')}"
            + (f"，第 {item['page']} 页" if item.get("page") else "")
            for item in citations
        )
        body += "\n\n## 引用清单\n\n" + references
    return body, citations


def _summary(report: str, fallback: str) -> str:
    paragraphs = [
        re.sub(r"^#+\s*", "", item.strip())
        for item in re.split(r"\n\s*\n", report)
        if item.strip() and not item.lstrip().startswith("## 引用清单")
    ]
    return truncate_tokens(paragraphs[0] if paragraphs else fallback, 600)


async def write_report(run_id: str) -> None:
    settings = get_settings()
    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        if not run:
            return
        profile = session.get(ModelProfile, run.model_profile_id)
        objective = session.get(Message, run.user_message_id)
        assistant = session.get(Message, run.assistant_message_id)
        steps = list(
            session.scalars(
                select(ResearchStep)
                .where(ResearchStep.run_id == run.id)
                .order_by(ResearchStep.position)
            )
        )
        if not profile or not objective or not assistant:
            raise RuntimeError("报告写作缺少必要数据")
        step_context = "\n".join(
            f"- {step.title} | {step.status} | "
            f"{json.loads(step.review_json or '{}').get('summary', '')}"
            for step in steps
        )
        history_budget = min(
            settings.research_branch_history_max_tokens,
            context_limits(profile, "deep").history_tokens,
        )
        objective_text = truncate_tokens(objective.content, history_budget // 2)
        step_context = truncate_tokens(
            step_context, history_budget - history_budget // 2
        )
        prompt_prefix = (
            f"研究目标：{objective_text}\n\n步骤评审：\n{step_context}\n\n"
            f"Global Reviewer：{run.report_summary}\n"
            f"存在证据缺口：{'是' if run.has_evidence_gaps else '否'}\n\n"
            "生成完整 Markdown 研究报告，包含综合结论、主题发现、比较分析、争议、"
            "研究空白和未解决问题。证据不足处必须明确披露，不得用引用数量代替证据质量。\n\n"
            "证据：\n"
        )
        fixed_tokens = serialized_tokens(
            [
                {"role": "system", "content": WRITER_PROMPT},
                {"role": "user", "content": prompt_prefix},
            ]
        )
        limits = context_limits(profile, "deep", "off", fixed_tokens)
        evidence_budget = min(
            settings.research_final_evidence_max_tokens,
            max(0, limits.input_tokens - fixed_tokens),
        )
        evidence_text, evidence = _evidence_context(
            _collect_evidence(steps), evidence_budget
        )
        prompt = prompt_prefix + (evidence_text or "无可用证据")
        run.current_activity = "Writer 正在生成最终报告"
        session.commit()

    report, usage = await ModelClient(profile).complete_with_usage(
        [
            {"role": "system", "content": WRITER_PROMPT},
            {"role": "user", "content": prompt},
        ],
        max_tokens=min(
            settings.research_final_output_max_tokens,
            profile.max_output_tokens or settings.research_final_output_max_tokens,
            limits.output_tokens,
        ),
        thinking_enabled=False,
        thinking_effort="off",
    )
    if usage.get("finish_reason") == "length":
        raise RuntimeError("Writer 输出达到预算上限，报告未完整生成")
    if len(report.strip()) < 200:
        raise RuntimeError("Writer 未生成有效研究报告")
    report, citations = finalize_citations(report, evidence)
    if evidence and not citations:
        raise RuntimeError("Writer 未在正文中使用有效引用")

    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        assistant = session.get(Message, run.assistant_message_id) if run else None
        if not run or not assistant or run.status == "canceling":
            return
        summary = _summary(report, run.report_summary)
        run.status = "succeeded"
        run.stage = "done"
        run.current_activity = "研究报告已完成"
        run.report_summary = summary
        run.input_tokens += usage.get("input_tokens", 0)
        run.output_tokens += usage.get("output_tokens", 0)
        run.reasoning_tokens += usage.get("reasoning_tokens", 0)
        run.finished_at = utcnow()
        assistant.content = report
        assistant.report_summary = summary
        assistant.citations_json = json.dumps(citations, ensure_ascii=False)
        assistant.status = "succeeded"
        assistant.error = None
        add_event(session, run.id, "answer", "研究报告已生成")
        add_event(
            session,
            run.id,
            "citations",
            f"正文使用 {len(citations)} 条引用",
            citations=citations,
        )
        add_event(session, run.id, "done", "深度研究完成")
        session.commit()
