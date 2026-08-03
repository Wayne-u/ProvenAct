from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import select

from app.core.config import get_settings
from app.persistence.database import SessionLocal
from app.runtime.workspace.locks import workspace_lock
from app.runtime.workspace.mutations import WorkspaceMutationReceipt
from app.runtime.workspace.paths import Workspace
from app.runtime.workspace.snapshots import (
    SnapshotEntry,
    WorkspaceSnapshot,
    WorkspaceSnapshotStore,
)
from app.features.chat.runs.models import ToolExecution, WorkspacePatch


async def _finish_shielded(task: asyncio.Task):
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                return task.result()


async def _durable_thread_call(function, *args):
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError as canceled:
        await _finish_shielded(task)
        raise canceled


def _changed(before: SnapshotEntry | None, after: SnapshotEntry | None) -> bool:
    if before is None or after is None:
        return before is not after
    if before.kind != after.kind:
        return True
    if before.kind == "text":
        return before.sha256 != after.sha256 or before.mode != after.mode
    return (
        before.sha256,
        before.size,
        before.mtime_ns,
        before.mode,
    ) != (
        after.sha256,
        after.size,
        after.mtime_ns,
        after.mode,
    )


def _change_type(before: SnapshotEntry | None, after: SnapshotEntry | None) -> str:
    if before is None:
        return "created"
    if after is None:
        return "deleted"
    return "modified"


def _content_kind(before: SnapshotEntry | None, after: SnapshotEntry | None) -> str:
    entries = [entry for entry in (before, after) if entry is not None]
    return "text" if entries and all(entry.kind == "text" for entry in entries) else "metadata"


class WorkspaceMutationRecorder:
    def __init__(self, workspace: Workspace, store_root: Path | None = None) -> None:
        self.workspace = workspace
        self.store_root = store_root or get_settings().workspace_snapshot_dir
        self._store: WorkspaceSnapshotStore | None = None

    @property
    def store(self) -> WorkspaceSnapshotStore:
        if self._store is None:
            self._store = WorkspaceSnapshotStore(self.workspace, self.store_root)
        return self._store

    def _execution_id(
        self,
        run_id: str,
        call_id: str,
        tool_name: str,
        allowed_statuses: frozenset[str],
    ) -> str:
        with SessionLocal() as session:
            execution = session.scalar(
                select(ToolExecution).where(
                    ToolExecution.run_id == run_id,
                    ToolExecution.call_id == call_id,
                )
            )
            if (
                not execution
                or execution.tool_name != tool_name
                or execution.effect != "mutating"
                or execution.status not in allowed_statuses
            ):
                raise RuntimeError("修改型工具缺少可关联的运行审计记录")
            return execution.id

    @staticmethod
    def _persist(
        run_id: str,
        execution_id: str,
        before: WorkspaceSnapshot,
        after: WorkspaceSnapshot,
    ) -> tuple[str, ...]:
        paths = sorted(set(before.entries) | set(after.entries), key=str.casefold)
        changed_paths = []
        with SessionLocal() as session:
            for path in paths:
                previous = before.entries.get(path)
                current = after.entries.get(path)
                if not _changed(previous, current):
                    continue
                changed_paths.append(path)
                session.add(
                    WorkspacePatch(
                        run_id=run_id,
                        tool_execution_id=execution_id,
                        path=path,
                        change_type=_change_type(previous, current),
                        content_kind=_content_kind(previous, current),
                        before_sha256=previous.sha256 if previous else "",
                        after_sha256=current.sha256 if current else "",
                        before_blob_id=previous.blob_id if previous else "",
                        after_blob_id=current.blob_id if current else "",
                        before_tree_id=before.tree_id,
                        after_tree_id=after.tree_id,
                        before_size=previous.size if previous else None,
                        after_size=current.size if current else None,
                        before_mtime_ns=previous.mtime_ns if previous else None,
                        after_mtime_ns=current.mtime_ns if current else None,
                        before_mode=previous.mode if previous else None,
                        after_mode=current.mode if current else None,
                    )
                )
            session.commit()
        return tuple(changed_paths)

    def _capture_after(
        self,
        run_id: str,
        execution_id: str,
        before: WorkspaceSnapshot,
    ) -> tuple[str, ...]:
        after = self.store.capture()
        return self._persist(run_id, execution_id, before, after)

    def _persist_receipts(
        self,
        run_id: str,
        execution_id: str,
        receipts: tuple[WorkspaceMutationReceipt, ...],
    ) -> tuple[str, ...]:
        changed_paths: list[str] = []
        rows: list[WorkspacePatch] = []
        for receipt in receipts:
            before = receipt.before
            after = receipt.after
            if (
                before is not None
                and after is not None
                and before.sha256 == after.sha256
                and before.mode == after.mode
            ):
                continue
            if os.path.normcase(str(receipt.workspace_root.resolve())) != os.path.normcase(
                str(self.workspace.root)
            ):
                changed_paths.append(
                    (receipt.workspace_root / receipt.path).resolve().as_posix()
                )
                continue
            changed_paths.append(receipt.path)
            before_blob = self.store.objects.write_blob(before.content) if before else ""
            after_blob = self.store.objects.write_blob(after.content) if after else ""
            rows.append(
                WorkspacePatch(
                    run_id=run_id,
                    tool_execution_id=execution_id,
                    path=receipt.path,
                    change_type=receipt.change_type,
                    content_kind="text",
                    before_sha256=before.sha256 if before else "",
                    after_sha256=after.sha256 if after else "",
                    before_blob_id=before_blob,
                    after_blob_id=after_blob,
                    before_tree_id=None,
                    after_tree_id=None,
                    before_size=before.size if before else None,
                    after_size=after.size if after else None,
                    before_mtime_ns=before.mtime_ns if before else None,
                    after_mtime_ns=after.mtime_ns if after else None,
                    before_mode=before.mode if before else None,
                    after_mode=after.mode if after else None,
                )
            )
        if rows:
            with SessionLocal.begin() as session:
                session.add_all(rows)
        return tuple(changed_paths)

    async def record_receipts(
        self,
        run_id: str,
        call_id: str,
        tool_name: str,
        receipts: tuple[WorkspaceMutationReceipt, ...],
    ) -> tuple[str, ...]:
        execution_id = await _durable_thread_call(
            self._execution_id,
            run_id,
            call_id,
            tool_name,
            frozenset({"running"}),
        )
        return await _durable_thread_call(
            self._persist_receipts,
            run_id,
            execution_id,
            receipts,
        )

    @asynccontextmanager
    async def record(self, run_id: str, call_id: str, tool_name: str):
        async with self._record(
            run_id,
            call_id,
            tool_name,
            frozenset({"running"}),
        ) as changed_paths:
            yield changed_paths

    @asynccontextmanager
    async def record_background_task(
        self,
        run_id: str,
        call_id: str,
        tool_name: str,
    ):
        execution_id = await _durable_thread_call(
            self._execution_id,
            run_id,
            call_id,
            tool_name,
            frozenset({"running", "completed"}),
        )
        async with workspace_lock(self.workspace.root):
            before = await _durable_thread_call(self.store.capture)
        changed_paths: set[str] = set()
        try:
            yield changed_paths
        finally:
            async with workspace_lock(self.workspace.root):
                changed_paths.update(
                    await _durable_thread_call(
                        self._capture_after,
                        run_id,
                        execution_id,
                        before,
                    )
                )

    @asynccontextmanager
    async def _record(
        self,
        run_id: str,
        call_id: str,
        tool_name: str,
        allowed_statuses: frozenset[str],
    ):
        async with workspace_lock(self.workspace.root):
            execution_id = await _durable_thread_call(
                self._execution_id,
                run_id,
                call_id,
                tool_name,
                allowed_statuses,
            )
            before = await _durable_thread_call(self.store.capture)
            changed_paths: set[str] = set()
            try:
                yield changed_paths
            finally:
                changed_paths.update(
                    await _durable_thread_call(
                        self._capture_after,
                        run_id,
                        execution_id,
                        before,
                    )
                )
