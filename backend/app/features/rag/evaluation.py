from __future__ import annotations

import json
import math
import time

from sqlalchemy import delete, select

from ...ingestion.chunking import token_count
from ...persistence.database import SessionLocal
from ...persistence.models import (
    EvaluationCase,
    EvaluationDataset,
    EvaluationResult,
    EvaluationRun,
    ModelProfile,
)
from ..models.client import ModelClient
from .chat import answer_from_trace
from .retrieval import near_duplicate, retrieve


def recall_at_k(retrieved: list[str], relevant: set[str], k: int) -> float:
    return len(set(retrieved[:k]) & relevant) / len(relevant) if relevant else 0.0


def reciprocal_rank(retrieved: list[str], relevant: set[str], k: int = 10) -> float:
    return next((1.0 / rank for rank, item in enumerate(retrieved[:k], 1) if item in relevant), 0.0)


def ndcg_at_k(retrieved: list[str], relevant: set[str], k: int = 10) -> float:
    dcg = sum(
        1.0 / math.log2(rank + 1) for rank, item in enumerate(retrieved[:k], 1) if item in relevant
    )
    ideal = sum(1.0 / math.log2(rank + 1) for rank in range(1, min(len(relevant), k) + 1))
    return dcg / ideal if ideal else 0.0


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * fraction) - 1))
    return ordered[index]


def evidence_duplicate_rate(texts: list[str]) -> float:
    pairs = [
        (texts[left], texts[right])
        for left in range(len(texts))
        for right in range(left + 1, len(texts))
    ]
    return sum(near_duplicate(left, right) for left, right in pairs) / len(pairs) if pairs else 0.0


async def _judge(
    profile: ModelProfile,
    question: str,
    reference: str,
    answer: str,
    evidence: str,
    answerable: bool,
) -> tuple[dict[str, float], dict]:
    prompt = f"""评估知识库答案，只返回严格 JSON：
{{"correctness":0到1,"relevance":0到1,"faithfulness":0到1,"citation_support":0到1,"citation_completeness":0到1}}
问题：{question}
应当可回答：{answerable}
参考答案：{reference or "无"}
证据：{evidence}
答案：{answer}
"""
    raw, usage = await ModelClient(profile).complete_with_usage(
        [
            {"role": "system", "content": "你是严格的 RAG 评测器。"},
            {"role": "user", "content": prompt},
        ],
        temperature=0,
        max_tokens=180,
        response_format={"type": "json_object"},
    )
    values = json.loads(raw[raw.find("{") : raw.rfind("}") + 1])
    metrics = {
        key: max(0.0, min(1.0, float(values[key])))
        for key in (
            "correctness",
            "relevance",
            "faithfulness",
            "citation_support",
            "citation_completeness",
        )
    }
    usage.update({"budget_type": "evaluation_judge", "output_limit": 180})
    return metrics, usage


async def process_evaluation_run(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(EvaluationRun, run_id)
        if not run:
            return
        dataset = session.get(EvaluationDataset, run.dataset_id)
        config = json.loads(run.config_json)
        answer_profile = session.get(ModelProfile, config["answer_profile_id"])
        judge_profile = session.get(ModelProfile, config["judge_profile_id"])
        if not dataset:
            raise ValueError("评测配置引用的数据不存在")
        if (
            not answer_profile
            or not answer_profile.is_enabled
            or not judge_profile
            or not judge_profile.is_enabled
        ):
            raise ValueError("评测配置引用的模型已失效或禁用")
        run.status = "running"
        session.execute(delete(EvaluationResult).where(EvaluationResult.run_id == run.id))
        session.commit()
        try:
            cases = list(
                session.scalars(
                    select(EvaluationCase).where(
                        EvaluationCase.dataset_id == dataset.id,
                        EvaluationCase.status == "approved",
                    )
                )
            )
            metric_rows: list[dict[str, float]] = []
            refusal_rows: list[tuple[bool, bool]] = []
            latency_rows: list[dict[str, float]] = []
            token_rows: list[dict[str, float]] = []
            for case in cases:
                started = time.perf_counter()
                trace = await retrieve(
                    session,
                    dataset.knowledge_base_id,
                    case.question,
                    chat_profile_id=answer_profile.id,
                    planner_profile_id=config.get("planner_profile_id"),
                    retrieval_folder_ids=json.loads(case.retrieval_folder_ids_json or "[]"),
                    budget_policy=config.get("context_budget_policy", "adaptive"),
                )
                retrieval_ms = int((time.perf_counter() - started) * 1000)
                generation_started = time.perf_counter()
                answer, citations, provider_usage = await answer_from_trace(
                    session,
                    dataset.knowledge_base_id,
                    case.question,
                    trace,
                    profile_id=answer_profile.id,
                )
                generation_ms = int((time.perf_counter() - generation_started) * 1000)
                expected_docs = set(json.loads(case.expected_document_ids_json or "[]"))
                expected_texts = json.loads(case.expected_evidence_texts_json or "[]")
                retrieved_docs = [item.document_id for item in trace.candidates]
                cited_docs = {item.document_id for item in citations}
                evidence_texts = [item.support_text for item in trace.selected_evidence]
                normalized_evidence = "\n".join(evidence_texts).casefold()
                refused = not citations
                judge, judge_usage = await _judge(
                    judge_profile,
                    case.question,
                    case.reference_answer,
                    answer,
                    "\n\n".join(item.support_text for item in trace.selected_evidence),
                    case.answerable,
                )
                row = {
                    "recall_5": recall_at_k(retrieved_docs, expected_docs, 5),
                    "recall_10": recall_at_k(retrieved_docs, expected_docs, 10),
                    "mrr_10": reciprocal_rank(retrieved_docs, expected_docs),
                    "ndcg_10": ndcg_at_k(retrieved_docs, expected_docs),
                    "evidence_text_hit_rate": (
                        sum(text.casefold() in normalized_evidence for text in expected_texts)
                        / len(expected_texts)
                        if expected_texts
                        else 0.0
                    ),
                    "evidence_duplicate_rate": evidence_duplicate_rate(evidence_texts),
                    "source_count": float(
                        len({item.document_id for item in trace.selected_evidence})
                    ),
                    "citation_precision": (
                        len(cited_docs & expected_docs) / len(cited_docs)
                        if cited_docs and expected_docs
                        else 0.0
                    ),
                    "citation_recall": (
                        len(cited_docs & expected_docs) / len(expected_docs)
                        if expected_docs
                        else 0.0
                    ),
                    **judge,
                }
                metric_rows.append(row)
                refusal_rows.append((not case.answerable, refused))
                latency = {
                    "planner_ms": float(trace.timings.get("planner_ms", 0)),
                    "retrieval_ms": float(trace.timings.get("retrieval_ms", retrieval_ms)),
                    "rerank_ms": float(trace.timings.get("rerank_ms", 0)),
                    "generation_ms": float(generation_ms),
                    "total_ms": float(int((time.perf_counter() - started) * 1000)),
                }
                model_calls = trace.model_calls + [provider_usage, judge_usage]
                usage = {
                    "evidence_tokens": float(
                        sum(item.token_count for item in trace.selected_evidence)
                    ),
                    "answer_tokens": float(token_count(answer)),
                    "input_tokens": float(sum(call.get("input_tokens", 0) for call in model_calls)),
                    "output_tokens": float(
                        sum(call.get("output_tokens", 0) for call in model_calls)
                    ),
                    "total_tokens": float(sum(call.get("total_tokens", 0) for call in model_calls)),
                    "model_calls": model_calls,
                }
                latency_rows.append(latency)
                token_rows.append(usage)
                session.add(
                    EvaluationResult(
                        run_id=run.id,
                        case_id=case.id,
                        answer=answer,
                        trace_json=trace.model_dump_json(),
                        citations_json=json.dumps(
                            [item.model_dump() for item in citations], ensure_ascii=False
                        ),
                        metrics_json=json.dumps(row),
                        latency_json=json.dumps(latency),
                        token_usage_json=json.dumps(usage),
                    )
                )
                session.commit()
            names = sorted({key for row in metric_rows for key in row})
            metrics = (
                {name: sum(row[name] for row in metric_rows) / len(metric_rows) for name in names}
                if metric_rows
                else {}
            )
            tp = sum(expected and actual for expected, actual in refusal_rows)
            fp = sum(not expected and actual for expected, actual in refusal_rows)
            fn = sum(expected and not actual for expected, actual in refusal_rows)
            precision = tp / (tp + fp) if tp + fp else 0.0
            recall = tp / (tp + fn) if tp + fn else 0.0
            metrics.update(
                {
                    "refusal_precision": precision,
                    "refusal_recall": recall,
                    "refusal_f1": 2 * precision * recall / (precision + recall)
                    if precision + recall
                    else 0.0,
                }
            )
            for name in ("planner_ms", "retrieval_ms", "rerank_ms", "generation_ms", "total_ms"):
                values = [row[name] for row in latency_rows]
                metrics[f"{name}_avg"] = sum(values) / len(values) if values else 0.0
                metrics[f"{name}_p50"] = percentile(values, 0.5)
                metrics[f"{name}_p95"] = percentile(values, 0.95)
            for name in (
                "evidence_tokens",
                "answer_tokens",
                "input_tokens",
                "output_tokens",
                "total_tokens",
            ):
                values = [row[name] for row in token_rows]
                metrics[f"{name}_avg"] = sum(values) / len(values) if values else 0.0
            run.metrics_json = json.dumps(metrics, ensure_ascii=False)
            run.status = "succeeded"
            session.commit()
        except Exception as exc:
            run.status = "failed"
            run.error = str(exc)[:2000]
            session.commit()
            raise
