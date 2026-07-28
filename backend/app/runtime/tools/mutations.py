from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Protocol

from app.runtime.workspace.mutations import WorkspaceMutationReceipt


class MutationRecorder(Protocol):
    def record(
        self,
        run_id: str,
        call_id: str,
        tool_name: str,
    ) -> AbstractAsyncContextManager[set[str]]: ...

    async def record_receipts(
        self,
        run_id: str,
        call_id: str,
        tool_name: str,
        receipts: tuple[WorkspaceMutationReceipt, ...],
    ) -> tuple[str, ...]: ...

    def record_background_task(
        self,
        run_id: str,
        call_id: str,
        tool_name: str,
    ) -> AbstractAsyncContextManager[set[str]]: ...
