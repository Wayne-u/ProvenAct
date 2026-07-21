import json

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.persistence.database import get_session
from app.persistence.models import Conversation, utcnow
from app.features.projects.models import Project
from app.features.chat.runs.models import ConversationPermissionGrant, ConversationRun, ToolApproval
from app.features.chat.api.presenters import run_read
from app.features.chat.runs.lifecycle import claim_run_project_write
from app.features.chat.api.schemas import ConversationRunRead, ToolApprovalDecision
from app.features.chat.runs.events import add_event

router = APIRouter(tags=["tool-approvals"])


def _details(approval: ToolApproval) -> dict:
    try:
        value = json.loads(approval.details_json or "{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(409, "工具审批详情已损坏") from exc
    if not isinstance(value, dict):
        raise HTTPException(409, "工具审批详情已损坏")
    return value


def _create_conversation_grants(
    session: Session,
    run: ConversationRun,
    approval: ToolApproval,
) -> int:
    details = _details(approval)
    execution_context = details.get("execution_context") or {}
    policy_hash = str(execution_context.get("policy_hash") or "")
    if len(policy_hash) != 64 or policy_hash != run.shell_policy_hash:
        raise HTTPException(422, "当前审批没有可复用的策略快照")
    candidates = {
        (str(request.get("permission") or ""), str(pattern))
        for request in details.get("permission_requests") or []
        for pattern in request.get("always_patterns") or []
        if request.get("permission") and pattern
    }
    if not candidates:
        raise HTTPException(422, "当前命令不允许创建聊天授权，请仅批准本次")
    existing = {
        (permission, pattern)
        for permission, pattern in session.execute(
            select(
                ConversationPermissionGrant.permission,
                ConversationPermissionGrant.pattern,
            ).where(
                ConversationPermissionGrant.conversation_id == run.conversation_id,
                ConversationPermissionGrant.policy_hash == policy_hash,
            )
        )
    }
    new_grants = candidates - existing
    session.add_all(
        ConversationPermissionGrant(
            conversation_id=run.conversation_id,
            permission=permission,
            pattern=pattern,
            policy_hash=policy_hash,
        )
        for permission, pattern in new_grants
    )
    return len(new_grants)


@router.post(
    "/runs/{run_id}/approvals/{approval_id}",
    response_model=ConversationRunRead,
)
def decide_tool_approval(
    run_id: str,
    approval_id: str,
    body: ToolApprovalDecision,
    session: Session = Depends(get_session),
):
    if not claim_run_project_write(session, run_id):
        raise HTTPException(404, "工具审批不存在")
    run = session.get(ConversationRun, run_id)
    approval = session.get(ToolApproval, approval_id)
    if not run or not approval or approval.run_id != run.id:
        raise HTTPException(404, "工具审批不存在")
    if run.status != "awaiting_approval" or approval.status != "pending":
        raise HTTPException(409, "工具审批已处理或运行状态已变化")
    decided_at = utcnow()
    decided_status = "approved" if body.decision != "reject" else "rejected"
    if body.decision == "conversation":
        _create_conversation_grants(session, run, approval)
    claimed = session.execute(
        update(ToolApproval)
        .where(
            ToolApproval.id == approval.id,
            ToolApproval.run_id == run.id,
            ToolApproval.status == "pending",
        )
        .values(status=decided_status, decision=body.decision, decided_at=decided_at)
    )
    if claimed.rowcount != 1:
        session.rollback()
        raise HTTPException(409, "工具审批已处理或运行状态已变化")
    action = "已批准" if body.decision != "reject" else "已拒绝"
    add_event(
        session,
        run.id,
        "approval_resolved",
        f"{approval.tool_name} {action}",
        status="succeeded" if body.decision != "reject" else "failed",
        detail=approval.reason,
    )
    remaining = session.scalar(
        select(func.count())
        .select_from(ToolApproval)
        .where(ToolApproval.run_id == run.id, ToolApproval.status == "pending")
    )
    if not remaining:
        transitioned = session.execute(
            update(ConversationRun)
            .where(
                ConversationRun.id == run.id,
                ConversationRun.status == "awaiting_approval",
            )
            .values(
                status="queued",
                stage="chatting",
                current_activity="审批已处理，等待继续执行",
            )
        )
        if transitioned.rowcount != 1:
            session.rollback()
            raise HTTPException(409, "运行状态已变化")
    session.commit()
    session.refresh(run)
    return run_read(session, run)


@router.post(
    "/conversations/{conversation_id}/tool-grants/reset",
    status_code=204,
)
def reset_tool_grants(
    conversation_id: str,
    session: Session = Depends(get_session),
) -> Response:
    conversation = session.scalar(
        select(Conversation)
        .join(Project, Project.id == Conversation.project_id)
        .where(
            Conversation.id == conversation_id,
            Project.archived_at.is_(None),
        )
    )
    if not conversation:
        raise HTTPException(404, "对话不存在或项目已归档")
    session.execute(
        ConversationPermissionGrant.__table__.delete().where(
            ConversationPermissionGrant.conversation_id == conversation_id
        )
    )
    session.commit()
    return Response(status_code=204)
