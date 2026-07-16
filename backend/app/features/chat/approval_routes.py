from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ...persistence.database import get_session
from ...persistence.models import utcnow
from .models import ConversationRun, ToolApproval
from .router import run_read
from .run_locking import claim_run_project_write
from .schemas import ConversationRunRead, ToolApprovalDecision
from .run_events import add_event

router = APIRouter(tags=["tool-approvals"])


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
    decided_status = "approved" if body.decision == "approve" else "rejected"
    claimed = session.execute(
        update(ToolApproval)
        .where(
            ToolApproval.id == approval.id,
            ToolApproval.run_id == run.id,
            ToolApproval.status == "pending",
        )
        .values(status=decided_status, decided_at=decided_at)
    )
    if claimed.rowcount != 1:
        session.rollback()
        raise HTTPException(409, "工具审批已处理或运行状态已变化")
    if body.decision == "approve":
        session.execute(
            update(ToolApproval)
            .where(
                ToolApproval.run_id == run.id,
                ToolApproval.rule_key == approval.rule_key,
                ToolApproval.status == "pending",
            )
            .values(status="approved", decided_at=decided_at)
        )
    action = "已批准" if body.decision == "approve" else "已拒绝"
    add_event(
        session,
        run.id,
        "approval_resolved",
        f"{approval.tool_name} {action}",
        status="succeeded" if body.decision == "approve" else "failed",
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
