from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select, update

from app.features.chat.runs.models import ConversationRun
from app.features.tasks.models import RuntimeTask
from app.persistence.database import SessionLocal
from app.persistence.models import utcnow
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.contracts import ToolContext
from app.runtime.tools.execution_profile import (
    ToolExecutionProfile,
    workspace_write_profile,
)


TaskStatus = Literal[
    "queued",
    "running",
    "canceling",
    "succeeded",
    "failed",
    "canceled",
    "interrupted",
]
TaskWork = Callable[[str], Awaitable["TaskCompletion"]]


@dataclass(frozen=True)
class TaskCompletion:
    status: Literal["succeeded", "failed"]
    result: dict[str, Any]
    error: str = ""


@dataclass
class _ActiveTask:
    task: asyncio.Task[None]
    finished: asyncio.Event


class TaskRegistry:
    def __init__(self) -> None:
        self._active: dict[str, _ActiveTask] = {}
        self._stopping = False

    async def start(self) -> None:
        self._stopping = False
        with SessionLocal.begin() as session:
            session.execute(
                update(RuntimeTask)
                .where(RuntimeTask.status.in_({"queued", "running", "canceling"}))
                .values(
                    status="interrupted",
                    error="服务重启，后台任务已中断",
                    finished_at=utcnow(),
                )
            )

    async def stop(self) -> None:
        self._stopping = True
        active = list(self._active.values())
        for item in active:
            item.task.cancel()
        await asyncio.gather(
            *(item.task for item in active),
            return_exceptions=True,
        )
        with SessionLocal.begin() as session:
            session.execute(
                update(RuntimeTask)
                .where(RuntimeTask.status.in_({"queued", "running", "canceling"}))
                .values(
                    status="interrupted",
                    error="服务停止，后台任务已中断",
                    finished_at=utcnow(),
                )
            )

    def submit(
        self,
        run_id: str,
        call_id: str,
        kind: str,
        execution_plan: dict[str, Any],
        work: TaskWork,
    ) -> str:
        with SessionLocal.begin() as session:
            record = RuntimeTask(
                run_id=run_id,
                call_id=call_id,
                kind=kind,
                execution_plan_json=json.dumps(
                    execution_plan,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            )
            session.add(record)
            session.flush()
            task_id = record.id
        finished = asyncio.Event()
        task = asyncio.create_task(
            self._run(task_id, work, finished),
            name=f"runtime-task-{task_id}",
        )
        self._active[task_id] = _ActiveTask(task, finished)
        task.add_done_callback(
            lambda completed: self._discard(task_id, completed, finished)
        )
        return task_id

    def _discard(
        self,
        task_id: str,
        task: asyncio.Task[None],
        finished: asyncio.Event,
    ) -> None:
        finished.set()
        active = self._active.get(task_id)
        if active and active.task is task:
            self._active.pop(task_id, None)

    async def _run(
        self,
        task_id: str,
        work: TaskWork,
        finished: asyncio.Event,
    ) -> None:
        self._update(task_id, status="running", started=True)
        try:
            completion = await work(task_id)
        except asyncio.CancelledError:
            status = "interrupted" if self._stopping else "canceled"
            self._update(
                task_id,
                status=status,
                error=(
                    "服务停止，后台任务已中断"
                    if self._stopping
                    else "后台任务已停止"
                ),
                finished=True,
            )
            raise
        except Exception as exc:
            self._update(
                task_id,
                status="failed",
                error=str(exc),
                finished=True,
            )
        else:
            self._update(
                task_id,
                status=completion.status,
                result=completion.result,
                error=completion.error,
                finished=True,
            )
        finally:
            self._active.pop(task_id, None)
            self.requeue_waiting_run_for_task(task_id)
            finished.set()

    @staticmethod
    def _update(
        task_id: str,
        *,
        status: TaskStatus,
        result: dict[str, Any] | None = None,
        error: str = "",
        started: bool = False,
        finished: bool = False,
    ) -> None:
        values: dict[str, Any] = {"status": status, "error": error or None}
        if result is not None:
            values["result_json"] = json.dumps(result, ensure_ascii=False)
        if started:
            values["started_at"] = utcnow()
        if finished:
            values["finished_at"] = utcnow()
        with SessionLocal.begin() as session:
            session.execute(
                update(RuntimeTask).where(RuntimeTask.id == task_id).values(**values)
            )

    def update_running_result(self, task_id: str, result: dict[str, Any]) -> None:
        self._update(task_id, status="running", result=result)

    @staticmethod
    def guard_workspace_access(
        _context: ToolContext,
        profile: ToolExecutionProfile,
    ) -> None:
        if profile.access == "none":
            return
        with SessionLocal() as session:
            tasks = list(
                session.execute(
                    select(RuntimeTask, ConversationRun.workspace_root)
                    .join(ConversationRun, RuntimeTask.run_id == ConversationRun.id)
                    .where(
                        RuntimeTask.kind == "shell_join",
                        RuntimeTask.status.in_({"queued", "running", "canceling"}),
                    )
                )
            )
        blockers = []
        for task, workspace_root in tasks:
            if (
                not workspace_root
                or profile.normalized_root
                != workspace_write_profile(Path(workspace_root)).normalized_root
            ):
                continue
            plan = json.loads(task.execution_plan_json or "{}")
            active_access = str(plan.get("access") or "")
            conflict = (
                active_access == "workspace_write"
                and profile.access == "workspace_write"
            ) or (
                active_access == "workspace_read"
                and profile.access in {"path_write", "workspace_write"}
            )
            if conflict:
                blockers.append(task.id)
        if blockers:
            raise ToolFailure(
                "Shell 任务仍在使用工作区；请先继续不冲突的工作，任务结束后系统会主动通知",
                code="WORKSPACE_BUSY",
                retryable=True,
                details={"task_ids": blockers},
            )

    @staticmethod
    def active_join_task_ids(run_id: str) -> tuple[str, ...]:
        with SessionLocal() as session:
            return tuple(
                session.scalars(
                    select(RuntimeTask.id)
                    .where(
                        RuntimeTask.run_id == run_id,
                        RuntimeTask.kind == "shell_join",
                        RuntimeTask.status.in_({"queued", "running", "canceling"}),
                    )
                    .order_by(RuntimeTask.created_at, RuntimeTask.id)
                )
            )

    @classmethod
    def requeue_waiting_run_for_task(cls, task_id: str) -> bool:
        with SessionLocal() as session:
            task = session.get(RuntimeTask, task_id)
            if not task or task.kind != "shell_join":
                return False
            return cls._requeue_waiting_run(session, task.run_id)

    @classmethod
    def requeue_waiting_run_if_ready(cls, run_id: str) -> bool:
        with SessionLocal() as session:
            return cls._requeue_waiting_run(session, run_id)

    @staticmethod
    def _requeue_waiting_run(session, run_id: str) -> bool:
        active_task = session.scalar(
            select(RuntimeTask.id)
            .where(
                RuntimeTask.run_id == run_id,
                RuntimeTask.kind == "shell_join",
                RuntimeTask.status.in_({"queued", "running", "canceling"}),
            )
            .limit(1)
        )
        run = session.get(ConversationRun, run_id)
        if active_task or not run or run.status != "waiting_task":
            return False
        run.status = "queued"
        run.stage = "queued"
        run.current_activity = "Shell 任务已完成，等待继续"
        session.commit()
        return True

    async def cancel_join_tasks(self, run_id: str) -> None:
        task_ids = self.active_join_task_ids(run_id)
        await asyncio.gather(
            *(self.cancel(run_id, task_id) for task_id in task_ids),
            return_exceptions=False,
        )

    async def read(
        self,
        run_id: str,
        task_id: str,
        *,
        wait_seconds: float = 0,
    ) -> dict[str, Any]:
        self._authorize(run_id, task_id)
        active = self._active.get(task_id)
        if active and wait_seconds:
            try:
                await asyncio.wait_for(active.finished.wait(), wait_seconds)
            except TimeoutError:
                pass
        with SessionLocal() as session:
            record = session.get(RuntimeTask, task_id)
            if not record:
                raise ToolFailure("后台任务不存在", code="TASK_NOT_FOUND")
            return {
                "task_id": record.id,
                "run_id": record.run_id,
                "call_id": record.call_id,
                "kind": record.kind,
                "status": record.status,
                "result": json.loads(record.result_json or "{}"),
                "error": record.error or "",
                "created_at": record.created_at.isoformat(),
                "started_at": record.started_at.isoformat() if record.started_at else None,
                "finished_at": (
                    record.finished_at.isoformat() if record.finished_at else None
                ),
            }

    async def cancel(self, run_id: str, task_id: str) -> dict[str, Any]:
        self._authorize(run_id, task_id)
        active = self._active.get(task_id)
        if active:
            self._update(
                task_id,
                status="canceling",
            )
            active.task.cancel()
            await asyncio.gather(active.task, return_exceptions=True)
            with SessionLocal() as session:
                record = session.get(RuntimeTask, task_id)
                if record and record.status == "canceling":
                    record.status = "canceled"
                    record.error = "后台任务已停止"
                    record.finished_at = utcnow()
                    session.commit()
        return await self.read(run_id, task_id)

    @staticmethod
    def execution_plan(task_id: str) -> dict[str, Any]:
        with SessionLocal() as session:
            record = session.get(RuntimeTask, task_id)
            if not record:
                raise RuntimeError("后台任务记录不存在")
            payload = json.loads(record.execution_plan_json)
        if not isinstance(payload, dict):
            raise RuntimeError("后台任务执行计划无效")
        return payload

    @staticmethod
    def _authorize(run_id: str, task_id: str) -> None:
        with SessionLocal() as session:
            current_conversation_id = session.scalar(
                select(ConversationRun.conversation_id)
                .where(ConversationRun.id == run_id)
            )
            owner_conversation_id = session.scalar(
                select(ConversationRun.conversation_id)
                .join(RuntimeTask, RuntimeTask.run_id == ConversationRun.id)
                .where(RuntimeTask.id == task_id)
            )
            if (
                not current_conversation_id
                or not owner_conversation_id
                or current_conversation_id != owner_conversation_id
            ):
                raise ToolFailure("后台任务不存在", code="TASK_NOT_FOUND")


task_registry = TaskRegistry()
