from __future__ import annotations

import json
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...model_client import ModelClient
from ...models import KnowledgeBase, ModelProfile
from ...schemas import Citation, RetrievalTrace


def citations_from_trace(trace: RetrievalTrace, limit: int = 8) -> list[Citation]:
    return [
        Citation(
            index=index,
            chunk_id=hit.chunk_id,
            document_id=hit.document_id,
            document_name=hit.document_name,
            section=hit.section,
            page=hit.page,
            locator=hit.locator,
            excerpt=hit.text[:500],
            score=hit.rerank_score or 0,
        )
        for index, hit in enumerate(trace.hits[:limit], start=1)
    ]


def validate_citation_markers(text: str, citation_count: int) -> str:
    def replace(match: re.Match[str]) -> str:
        number = int(match.group(1))
        return match.group(0) if 1 <= number <= citation_count else ""

    return re.sub(r"\[(\d+)\]", replace, text)


def build_grounded_messages(question: str, citations: list[Citation]) -> list[dict[str, str]]:
    evidence = "\n\n".join(
        f"[{item.index}] {item.document_name} | {item.locator or item.section or '未标注位置'}\n{item.excerpt}"
        for item in citations
    )
    return [
        {
            "role": "system",
            "content": (
                "你是知识库研究助手。先直接给出归纳性结论，再按主题分点总结和比较。"
                "只能使用给定证据陈述事实，每个关键结论后标注证据编号，格式为 [1]。"
                "不要逐段复述原文，不要输出证据清单，不要只罗列引用。"
                "证据不足时明确说明无法从知识库确认。回答使用清晰、简洁的中文。"
            ),
        },
        {"role": "user", "content": f"问题：{question}\n\n证据：\n{evidence}"},
    ]


async def answer_from_trace(
    session: Session, knowledge_base_id: str, question: str, trace: RetrievalTrace
) -> tuple[str, list[Citation]]:
    kb = session.get(KnowledgeBase, knowledge_base_id)
    if not kb:
        raise ValueError("知识库不存在")
    if not trace.hits or (trace.hits[0].rerank_score or 0) < kb.evidence_threshold:
        return "知识库中没有找到足够可靠的依据，暂时无法回答这个问题。", []
    citations = citations_from_trace(trace)
    profile = session.scalar(
        select(ModelProfile).where(ModelProfile.kind == "chat", ModelProfile.is_default.is_(True))
    )
    if not profile:
        raise ValueError("尚未配置默认对话模型")
    answer = await ModelClient(profile).complete(build_grounded_messages(question, citations))
    return validate_citation_markers(answer.strip(), len(citations)), citations


def citations_json(citations: list[Citation]) -> str:
    return json.dumps([item.model_dump() for item in citations], ensure_ascii=False)
