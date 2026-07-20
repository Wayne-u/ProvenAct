from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Protocol


class MutationRecorder(Protocol):
    def record(
        self,
        run_id: str,
        call_id: str,
        tool_name: str,
    ) -> AbstractAsyncContextManager[set[str]]: ...
