from __future__ import annotations

import json
import math

from sqlalchemy import select

from .features.rag.chat import answer_from_trace
from .database import SessionLocal
from .model_client import ModelClient
from .models import EvaluationCase, EvaluationDataset, EvaluationRun, ModelProfile
from .features.rag.retrieval import retrieve


def recall_at_k(retrieved: list[str], relevant: set[str], k: int) -> float:
    if not relevant:
        return 0.0
    return len(set(retrieved[:k]) & relevant) / len(relevant)


def reciprocal_rank(retrieved: list[str], relevant: set[str], k: int = 10) -> float:
    for rank, item in enumerate(retrieved[:k], start=1):
        if item in relevant:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(retrieved: list[str], relevant: set[str], k: int = 10) -> float:
    dcg = sum(
        1.0 / math.log2(rank + 1)
        for rank, item in enumerate(retrieved[:k], start=1)
        if item in relevant
    )
    ideal = sum(1.0 / math.log2(rank + 1) for rank in range(1, min(len(relevant), k) + 1))
    return dcg / ideal if ideal else 0.0


async def judge_answer(
    profile: ModelProfile, question: str, reference: str, answer: str, evidence: str
) -> dict[str, float]:
    prompt = f"""请评估 RAG 答案，返回严格 JSON：
{{"faithfulness":0到1,"relevance":0到1,"correctness":0到1}}
问题：{question}
参考答案：{reference or "无"}
证据：{evidence}
待评答案：{answer}
只返回 JSON。"""
    raw = await ModelClient(profile).complete(
        [
            {"role": "system", "content": "你是严格的 RAG 评测器。"},
            {"role": "user", "content": prompt},
        ],
        temperature=0,
        max_tokens=120,
    )
    match = raw[raw.find("{") : raw.rfind("}") + 1]
    values = json.loads(match)
    return {
        key: max(0.0, min(1.0, float(values[key])))
        for key in ("faithfulness", "relevance", "correctness")
    }


async def process_evaluation_run(run_id: str) -> None:
    with SessionLocal() as session:
        run = session.get(EvaluationRun, run_id)
        if not run:
            return
        dataset = session.get(EvaluationDataset, run.dataset_id)
        if not dataset:
            raise ValueError("评测集不存在")
        profile = session.scalar(
            select(ModelProfile).where(
                ModelProfile.kind == "chat", ModelProfile.is_default.is_(True)
            )
        )
        if not profile:
            raise ValueError("尚未配置默认对话模型")
        run.status = "running"
        session.commit()
        try:
            cases = list(
                session.scalars(
                    select(EvaluationCase).where(EvaluationCase.dataset_id == dataset.id)
                )
            )
            results = []
            for case in cases:
                trace = await retrieve(session, dataset.knowledge_base_id, case.question)
                answer, _citations = await answer_from_trace(
                    session, dataset.knowledge_base_id, case.question, trace
                )
                relevant_chunks = set(json.loads(case.relevant_chunk_ids_json))
                relevant_docs = set(json.loads(case.relevant_document_ids_json))
                retrieved_chunks = [hit.chunk_id for hit in trace.hits]
                retrieved_docs = [hit.document_id for hit in trace.hits]
                relevant = relevant_chunks or relevant_docs
                retrieved = retrieved_chunks if relevant_chunks else retrieved_docs
                judge = await judge_answer(
                    profile,
                    case.question,
                    case.reference_answer,
                    answer,
                    "\n".join(hit.text for hit in trace.hits[:8]),
                )
                results.append(
                    {
                        "case_id": case.id,
                        "question": case.question,
                        "answer": answer,
                        "recall_5": recall_at_k(retrieved, relevant, 5),
                        "recall_10": recall_at_k(retrieved, relevant, 10),
                        "mrr_10": reciprocal_rank(retrieved, relevant),
                        "ndcg_10": ndcg_at_k(retrieved, relevant),
                        **judge,
                    }
                )
            metric_names = [
                "recall_5",
                "recall_10",
                "mrr_10",
                "ndcg_10",
                "faithfulness",
                "relevance",
                "correctness",
            ]
            metrics = {
                name: sum(item[name] for item in results) / len(results) if results else 0
                for name in metric_names
            }
            run.metrics_json = json.dumps(metrics, ensure_ascii=False)
            run.results_json = json.dumps(results, ensure_ascii=False)
            run.status = "succeeded"
            session.commit()
        except Exception as exc:
            run.status = "failed"
            run.error = str(exc)
            session.commit()
            raise
