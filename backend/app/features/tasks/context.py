from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.features.chat.runs.models import ConversationRun
from app.persistence.models import Conversation

from .models import RuntimeTask


def active_service_system_message(session: Session, project_id: str) -> str:
    rows = session.execute(
        select(RuntimeTask)
        .join(ConversationRun, ConversationRun.id == RuntimeTask.run_id)
        .join(Conversation, Conversation.id == ConversationRun.conversation_id)
        .where(
            Conversation.project_id == project_id,
            RuntimeTask.kind == "detached_service",
            RuntimeTask.status.in_({"queued", "running"}),
        )
        .order_by(RuntimeTask.created_at, RuntimeTask.id)
    ).scalars()
    services = []
    for task in rows:
        result = json.loads(task.result_json or "{}")
        if not isinstance(result, dict):
            raise RuntimeError(f"后台任务 {task.id} 的结果无效")
        services.append(
            {
                "task_id": task.id,
                "status": task.status,
                "pid": result.get("pid"),
                "shell_version": str(result.get("shell_version") or ""),
            }
        )
    if not services:
        return ""
    payload = json.dumps(
        services,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return (
        "以下是创建本 Run 时项目内活动 detached service 的只读快照。它们独立于本 Run，"
        "不属于 Run rollback。不要为了观察进度反复调用 task_status；只有当前任务确实依赖"
        "某个服务状态或用户要求管理它时，才使用快照中的真实 task_id 查询或取消。"
        f"\n<active_detached_services>{payload}</active_detached_services>"
    )
