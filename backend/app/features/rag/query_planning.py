from __future__ import annotations

import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...persistence.models import KnowledgeBase, ModelProfile
from ..models.client import ModelClient


CONTEXTUAL_MARKERS = (
    "它",
    "这些",
    "那些",
    "上述",
    "前者",
    "后者",
    "这个",
    "那个",
    "继续",
    "刚才",
)


class QueryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    mode: Literal["single", "multi"]
    intent: Literal["fact", "summary", "comparison", "procedural", "code", "exploratory"]
    standalone_question: str = Field(min_length=1)
    queries: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1, max_length=4)
    required_source_count: int = Field(ge=1, le=4)

    @model_validator(mode="after")
    def validate_query_count(self) -> QueryPlan:
        count = len(self.queries)
        if (self.mode == "single" and count != 1) or (
            self.mode == "multi" and count < 2
        ):
            raise ValueError("single 必须包含 1 条查询，multi 必须包含 2 到 4 条查询")
        if len({query.casefold() for query in self.queries}) != len(self.queries):
            raise ValueError("queries 不能包含重复查询")
        if self.mode == "multi" and self.standalone_question.casefold() not in {
            query.casefold() for query in self.queries
        }:
            raise ValueError("multi 的 queries 必须包含 standalone_question")
        return self


def _default_chat(session: Session) -> ModelProfile | None:
    return session.scalar(
        select(ModelProfile).where(
            ModelProfile.kind == "chat",
            ModelProfile.is_enabled.is_(True),
            ModelProfile.is_default.is_(True),
        )
    )


def _is_contextual(query: str) -> bool:
    return any(marker in query for marker in CONTEXTUAL_MARKERS) or bool(
        re.search(
            r"其(?:中|优势|缺点|特点|作用|实现|结果)|"
            r"该(?:方法|方案|组件|文档|问题|结论|系统)",
            query,
        )
    )


def _standalone(query: str, history: list[dict[str, str]] | None) -> str:
    if not history or not _is_contextual(query):
        return query
    previous = next(
        (item["content"] for item in reversed(history) if item["role"] == "user"),
        "",
    )
    return f"{previous}\n追问：{query}" if previous else query


def _needs_plan(query: str, history: list[dict[str, str]] | None) -> bool:
    markers = (
        "比较",
        "对比",
        "综合",
        "总结",
        "改进空间",
        "分别",
        "异同",
        "差异",
        "调用链",
        "调用关系",
        "依赖关系",
        "跨文件",
        "多个",
        "多种",
        "多方案",
        "多组件",
        "多资料",
        "多来源",
    )
    compound = query.count("？") + query.count("?") > 1 or bool(
        re.search(r"以及|并且|同时|分别|各自", query)
    )
    source_request = bool(
        re.search(
            r"(?:多(?:个|份)?|(?:至少)?[两二三四2-4](?:个|份)?).{0,3}(?:来源|资料|文档)",
            query,
        )
    )
    contextual = bool(history) and _is_contextual(query)
    return any(marker in query for marker in markers) or compound or source_request or contextual


def _validate_plan(raw: str) -> dict:
    return QueryPlan.model_validate_json(raw).model_dump()


async def _plan_query(
    session: Session,
    kb: KnowledgeBase,
    query: str,
    history: list[dict[str, str]] | None,
    selected_profile: ModelProfile | None,
    planner_profile_id: str | None = None,
    force: bool = False,
) -> tuple[dict, list[dict]]:
    standalone = _standalone(query, history)
    if not force and not _needs_plan(query, history):
        return {
            "mode": "single",
            "intent": "fact",
            "standalone_question": standalone,
            "queries": [standalone],
            "required_source_count": 1,
        }, []
    profile = (
        session.get(ModelProfile, planner_profile_id)
        if planner_profile_id
        else selected_profile or _default_chat(session)
    )
    if not profile or profile.kind != "chat" or not profile.is_enabled:
        raise ValueError("知识库没有有效的查询规划模型")
    prompt = (
        "把当前问题改写成脱离聊天记录也能理解的独立检索问题。"
        "只补全历史中已经明确出现的指代，不得扩大研究范围或编造实体、文献和结论。"
        "简单事实保持单查询；只有问题包含多个对象、比较维度或首次检索不足时才拆分，最多4个查询。"
        + ("首次单查询证据不足，请改用同义术语或拆分原问题，不得改换主题。" if force else "")
        + "比较问题在资料可用时 required_source_count 设为3；用户明确要求来源数量时按要求设置，最大4。"
        + "multi 的 queries 必须把 standalone_question 原样作为第一条，其余位置放子查询。"
        + "intent 必须选择最贴近交付形式的一项。字段不得缺失或增加，只返回JSON："
        '{"mode":"single|multi","intent":"fact|summary|comparison|procedural|code|exploratory",'
        '"standalone_question":"...","queries":["..."],"required_source_count":1}。\n'
        f"历史：{json.dumps(history or [], ensure_ascii=False)}\n问题：{query}"
    )
    client = ModelClient(profile)
    raw, usage = await client.complete_with_usage(
        [
            {"role": "system", "content": "你是检索查询规划器。"},
            {"role": "user", "content": prompt},
        ],
        temperature=0,
        max_tokens=600,
        thinking_enabled=False,
        response_format={"type": "json_object"},
    )
    model_calls = [
        {
            "budget_type": "retrieval_plan",
            "output_limit": 600,
            "model": profile.model,
            **usage,
        }
    ]
    try:
        return _validate_plan(raw), model_calls
    except ValidationError as exc:
        repaired, repair_usage = await client.complete_with_usage(
            [
                {
                    "role": "system",
                    "content": (
                        "修正为严格合法JSON，不要解释。只能包含 mode、intent、"
                        "standalone_question、queries、required_source_count；"
                        "multi 的 queries 必须包含 standalone_question。"
                    ),
                },
                {"role": "user", "content": f"校验错误：{exc}\n原输出：{raw}"},
            ],
            temperature=0,
            max_tokens=600,
            thinking_enabled=False,
            response_format={"type": "json_object"},
        )
        model_calls.append(
            {
                "budget_type": "retrieval_plan_repair",
                "output_limit": 600,
                "model": profile.model,
                **repair_usage,
            }
        )
        try:
            return _validate_plan(repaired), model_calls
        except ValidationError as repair_error:
            raise ValueError(
                f"查询规划修正后仍不符合严格结构：{repair_error}"
            ) from repair_error
