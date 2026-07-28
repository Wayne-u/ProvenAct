from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class MutationFileState:
    content: bytes
    sha256: str
    size: int
    mtime_ns: int
    mode: int


@dataclass(frozen=True)
class WorkspaceMutationReceipt:
    workspace_root: Path
    path: str
    before: MutationFileState | None
    after: MutationFileState | None

    @property
    def change_type(self) -> str:
        if self.before is None:
            return "created"
        if self.after is None:
            return "deleted"
        return "modified"
