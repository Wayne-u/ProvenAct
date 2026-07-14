import csv
import io
import json

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...persistence.database import get_session
from ...persistence.models import (
    Conversation,
    EvaluationCase,
    EvaluationDataset,
    EvaluationResult,
    EvaluationRun,
    IngestionJob,
    KnowledgeBase,
    Message,
    ModelProfile,
)
from .schemas import (
    EvaluationCaseCreate,
    EvaluationCaseUpdate,
    EvaluationDatasetCreate,
    EvaluationDatasetRead,
    EvaluationResultReview,
    EvaluationRunCreate,
    EvaluationRunRead,
)
from .capabilities import require_rag

router = APIRouter(tags=["evaluations"])


def _case_payload(case: EvaluationCase) -> dict:
    return {
        "id": case.id,
        "question": case.question,
        "reference_answer": case.reference_answer,
        "answerable": case.answerable,
        "expected_document_ids": json.loads(case.expected_document_ids_json or "[]"),
        "expected_evidence_texts": json.loads(case.expected_evidence_texts_json or "[]"),
        "retrieval_folder_ids": json.loads(case.retrieval_folder_ids_json or "[]"),
        "tags": json.loads(case.tags_json or "[]"),
        "notes": case.notes,
        "status": case.status,
    }


def _new_case(dataset_id: str, body: EvaluationCaseCreate) -> EvaluationCase:
    return EvaluationCase(
        dataset_id=dataset_id,
        question=body.question,
        reference_answer=body.reference_answer,
        answerable=body.answerable,
        expected_document_ids_json=json.dumps(body.expected_document_ids),
        expected_evidence_texts_json=json.dumps(body.expected_evidence_texts, ensure_ascii=False),
        retrieval_folder_ids_json=json.dumps(body.retrieval_folder_ids),
        tags_json=json.dumps(body.tags, ensure_ascii=False),
        notes=body.notes,
        status=body.status,
    )


@router.get("/evaluations/datasets", response_model=list[EvaluationDatasetRead])
def list_datasets(
    knowledge_base_id: str | None = None, session: Session = Depends(get_session)
):
    query = select(EvaluationDataset)
    if knowledge_base_id:
        query = query.where(EvaluationDataset.knowledge_base_id == knowledge_base_id)
    return list(session.scalars(query.order_by(EvaluationDataset.created_at.desc())))


@router.post("/evaluations/datasets", response_model=EvaluationDatasetRead, status_code=201)
def create_dataset(body: EvaluationDatasetCreate, session: Session = Depends(get_session)):
    if not session.get(KnowledgeBase, body.knowledge_base_id):
        raise HTTPException(404, "知识库不存在")
    dataset = EvaluationDataset(**body.model_dump())
    session.add(dataset)
    session.commit()
    return dataset


@router.post("/evaluations/datasets/{dataset_id}/cases", status_code=201)
def add_case(
    dataset_id: str, body: EvaluationCaseCreate, session: Session = Depends(get_session)
):
    if not session.get(EvaluationDataset, dataset_id):
        raise HTTPException(404, "评测集不存在")
    case = _new_case(dataset_id, body)
    session.add(case)
    session.commit()
    return {"id": case.id}


@router.get("/evaluations/datasets/{dataset_id}/cases")
def list_cases(dataset_id: str, session: Session = Depends(get_session)):
    return [
        _case_payload(case)
        for case in session.scalars(
            select(EvaluationCase)
            .where(EvaluationCase.dataset_id == dataset_id)
            .order_by(EvaluationCase.created_at)
        )
    ]


@router.patch("/evaluations/cases/{case_id}")
def update_case(
    case_id: str, body: EvaluationCaseUpdate, session: Session = Depends(get_session)
):
    case = session.get(EvaluationCase, case_id)
    if not case:
        raise HTTPException(404, "评测用例不存在")
    json_fields = {
        "expected_document_ids": "expected_document_ids_json",
        "expected_evidence_texts": "expected_evidence_texts_json",
        "retrieval_folder_ids": "retrieval_folder_ids_json",
        "tags": "tags_json",
    }
    for key, value in body.model_dump(exclude_unset=True).items():
        if key in json_fields:
            setattr(case, json_fields[key], json.dumps(value, ensure_ascii=False))
        else:
            setattr(case, key, value)
    session.commit()
    return _case_payload(case)


@router.get("/evaluations/datasets/{dataset_id}/cases/export")
def export_cases(
    dataset_id: str,
    format: str = "json",
    session: Session = Depends(get_session),
):
    if not session.get(EvaluationDataset, dataset_id):
        raise HTTPException(404, "评测集不存在")
    cases = [
        _case_payload(case)
        for case in session.scalars(
            select(EvaluationCase)
            .where(EvaluationCase.dataset_id == dataset_id)
            .order_by(EvaluationCase.created_at)
        )
    ]
    if format == "json":
        return Response(
            json.dumps(cases, ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="evaluation-{dataset_id}.json"'},
        )
    if format != "csv":
        raise HTTPException(422, "导出格式只支持 json 或 csv")
    output = io.StringIO()
    fields = [
        "question",
        "reference_answer",
        "answerable",
        "expected_document_ids",
        "expected_evidence_texts",
        "retrieval_folder_ids",
        "tags",
        "notes",
        "status",
    ]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for case in cases:
        writer.writerow(
            {
                key: json.dumps(case[key], ensure_ascii=False)
                if isinstance(case[key], list)
                else case[key]
                for key in fields
            }
        )
    return Response(
        "\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="evaluation-{dataset_id}.csv"'},
    )


@router.post("/evaluations/datasets/{dataset_id}/cases/import")
async def import_cases(
    dataset_id: str,
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
):
    if not session.get(EvaluationDataset, dataset_id):
        raise HTTPException(404, "评测集不存在")
    content = await file.read(5 * 1024 * 1024 + 1)
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(413, "评测用例文件不能超过 5 MB")
    try:
        text_content = content.decode("utf-8-sig")
        if (file.filename or "").lower().endswith(".csv"):
            payloads = []
            for row in csv.DictReader(io.StringIO(text_content)):
                payloads.append(
                    {
                        **row,
                        "answerable": str(row.get("answerable", "true")).lower()
                        in {"true", "1", "yes"},
                        **{
                            key: json.loads(row.get(key) or "[]")
                            for key in (
                                "expected_document_ids",
                                "expected_evidence_texts",
                                "retrieval_folder_ids",
                                "tags",
                            )
                        },
                    }
                )
        else:
            payloads = json.loads(text_content)
        values = [EvaluationCaseCreate.model_validate(item) for item in payloads]
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(422, f"评测用例文件无效：{exc}") from exc
    session.add_all(_new_case(dataset_id, body) for body in values)
    session.commit()
    return {"imported": len(values)}


@router.post("/evaluations/datasets/{dataset_id}/cases/from-message/{message_id}")
def case_from_message(
    dataset_id: str,
    message_id: str,
    session: Session = Depends(get_session),
):
    dataset = session.get(EvaluationDataset, dataset_id)
    message = session.get(Message, message_id)
    if not dataset or not message or message.role != "user":
        raise HTTPException(404, "评测集或用户消息不存在")
    conversation = session.get(Conversation, message.conversation_id)
    if not conversation or conversation.knowledge_base_id != dataset.knowledge_base_id:
        raise HTTPException(422, "消息不属于评测集的知识库")
    answer = session.scalar(
        select(Message)
        .where(
            Message.conversation_id == message.conversation_id,
            Message.role == "assistant",
            Message.created_at >= message.created_at,
        )
        .order_by(Message.created_at)
    )
    citations = json.loads(answer.citations_json or "[]") if answer else []
    case = EvaluationCase(
        dataset_id=dataset_id,
        question=message.content,
        reference_answer=answer.content if answer and answer.status == "succeeded" else "",
        expected_document_ids_json=json.dumps(
            list(dict.fromkeys(item["document_id"] for item in citations))
        ),
        retrieval_folder_ids_json=message.retrieval_folder_ids_json or "[]",
        notes="从聊天加入，需人工审核",
        status="draft",
    )
    session.add(case)
    session.commit()
    return {"id": case.id, "status": case.status}


@router.post(
    "/evaluations/datasets/{dataset_id}/runs", response_model=EvaluationRunRead, status_code=202
)
async def start_run(
    dataset_id: str,
    body: EvaluationRunCreate,
    session: Session = Depends(get_session),
):
    dataset = session.get(EvaluationDataset, dataset_id)
    if not dataset:
        raise HTTPException(404, "评测集不存在")
    kb = session.get(KnowledgeBase, dataset.knowledge_base_id)
    answer = session.get(ModelProfile, body.answer_profile_id)
    judge = session.get(ModelProfile, body.judge_profile_id)
    planner = (
        session.get(ModelProfile, body.planner_profile_id) if body.planner_profile_id else None
    )
    if (
        not answer
        or answer.kind != "chat"
        or not answer.is_enabled
        or not judge
        or judge.kind != "chat"
        or not judge.is_enabled
    ):
        raise HTTPException(422, "被测模型或裁判模型无效")
    if body.planner_profile_id and (
        not planner or planner.kind != "chat" or not planner.is_enabled
    ):
        raise HTTPException(422, "规划模型无效")
    if not kb:
        raise HTTPException(404, "知识库不存在")
    embedding = await require_rag(session, kb)
    run = EvaluationRun(
        dataset_id=dataset_id,
        config_json=json.dumps(
            {
                "answer_profile_id": answer.id,
                "judge_profile_id": judge.id,
                "planner_profile_id": planner.id if planner else None,
                "context_budget_policy": body.context_budget_policy,
                "chat_model": answer.model,
                "embedding_model": embedding.model if embedding else None,
                "evidence_threshold": kb.evidence_threshold if kb else None,
                "retrieval": {"vector_top_k": 30, "fts_top_k": 30, "rerank_top_k": 30},
            }
        ),
    )
    session.add(run)
    session.flush()
    session.add(
        IngestionJob(
            knowledge_base_id=dataset.knowledge_base_id,
            job_type="evaluate",
            payload_json=json.dumps({"run_id": run.id}),
        )
    )
    session.commit()
    return run


@router.get("/evaluations/runs", response_model=list[EvaluationRunRead])
def list_runs(dataset_id: str | None = None, session: Session = Depends(get_session)):
    query = select(EvaluationRun)
    if dataset_id:
        query = query.where(EvaluationRun.dataset_id == dataset_id)
    return list(session.scalars(query.order_by(EvaluationRun.created_at.desc()).limit(100)))


@router.get("/evaluations/runs/{run_id}/results")
def list_results(run_id: str, session: Session = Depends(get_session)):
    if not session.get(EvaluationRun, run_id):
        raise HTTPException(404, "评测运行不存在")
    return [
        {
            "id": item.id,
            "case_id": item.case_id,
            "answer": item.answer,
            "trace": json.loads(item.trace_json),
            "citations": json.loads(item.citations_json),
            "metrics": json.loads(item.metrics_json),
            "latency": json.loads(item.latency_json),
            "token_usage": json.loads(item.token_usage_json),
            "human_score": item.human_score,
            "human_notes": item.human_notes,
        }
        for item in session.scalars(
            select(EvaluationResult)
            .where(EvaluationResult.run_id == run_id)
            .order_by(EvaluationResult.created_at)
        )
    ]


@router.patch("/evaluations/results/{result_id}")
def review_result(
    result_id: str, body: EvaluationResultReview, session: Session = Depends(get_session)
):
    result = session.get(EvaluationResult, result_id)
    if not result:
        raise HTTPException(404, "评测结果不存在")
    result.human_score = body.human_score
    result.human_notes = body.human_notes
    session.commit()
    return {"id": result.id, **body.model_dump()}
