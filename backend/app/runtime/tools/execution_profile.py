from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


ToolEffect = Literal["read_only", "mutating"]
MutationAuditOwner = Literal["runtime", "handler"]
AccessLockOwner = Literal["runtime", "handler"]
ToolAccessMode = Literal[
    "none",
    "path_read",
    "workspace_read",
    "path_write",
    "workspace_write",
]


def _normalized(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path.resolve(strict=False))))


@dataclass(frozen=True)
class ToolExecutionProfile:
    effect: ToolEffect = "read_only"
    access: ToolAccessMode = "none"
    workspace_root: Path | None = None
    paths: tuple[Path, ...] = ()
    batchable: bool = True
    access_lock: AccessLockOwner = "runtime"
    mutation_audit: MutationAuditOwner = "runtime"

    def __post_init__(self) -> None:
        workspace_access = self.access in {"workspace_read", "workspace_write"}
        path_access = self.access in {"path_read", "path_write"}
        if self.access == "none" and (self.workspace_root is not None or self.paths):
            raise ValueError("无工作区访问的执行计划不能声明路径")
        if (workspace_access or path_access) and self.workspace_root is None:
            raise ValueError("工作区访问计划必须声明 workspace_root")
        if workspace_access and self.paths:
            raise ValueError("工作区级访问计划不能声明单独路径")
        if path_access and not self.paths:
            raise ValueError("路径级访问计划必须声明至少一个路径")
        if self.access in {"path_write", "workspace_write"} and self.effect != "mutating":
            raise ValueError("写入访问计划必须声明 mutating effect")
        if self.effect == "mutating" and self.access in {"path_read", "workspace_read"}:
            raise ValueError("修改型执行计划不能只声明读取锁")

    @property
    def normalized_root(self) -> str:
        return _normalized(self.workspace_root) if self.workspace_root else ""

    @property
    def normalized_paths(self) -> tuple[str, ...]:
        return tuple(sorted({_normalized(path) for path in self.paths}))

    @property
    def records_workspace_mutation(self) -> bool:
        return (
            self.access in {"path_write", "workspace_write"}
            and self.mutation_audit == "runtime"
        )

    @property
    def acquires_runtime_access(self) -> bool:
        return self.access != "none" and self.access_lock == "runtime"


def parallel_profile() -> ToolExecutionProfile:
    return ToolExecutionProfile()


def serial_profile(*, effect: ToolEffect = "read_only") -> ToolExecutionProfile:
    return ToolExecutionProfile(effect=effect, batchable=False)


def workspace_read_profile(root: Path) -> ToolExecutionProfile:
    return ToolExecutionProfile(access="workspace_read", workspace_root=root)


def workspace_write_profile(root: Path) -> ToolExecutionProfile:
    return ToolExecutionProfile(
        effect="mutating",
        access="workspace_write",
        workspace_root=root,
        batchable=False,
    )


def path_read_profile(root: Path, *paths: Path) -> ToolExecutionProfile:
    return ToolExecutionProfile(
        access="path_read",
        workspace_root=root,
        paths=tuple(paths),
    )


def path_write_profile(root: Path, *paths: Path) -> ToolExecutionProfile:
    return ToolExecutionProfile(
        effect="mutating",
        access="path_write",
        workspace_root=root,
        paths=tuple(paths),
    )


def profiles_compatible(
    first: ToolExecutionProfile,
    second: ToolExecutionProfile,
) -> bool:
    if not first.batchable or not second.batchable:
        return False
    if first.access == "none" or second.access == "none":
        return True
    if first.normalized_root != second.normalized_root:
        return True
    if "workspace_write" in {first.access, second.access}:
        return False
    if first.access == "workspace_read" or second.access == "workspace_read":
        return first.access != "path_write" and second.access != "path_write"
    if first.access == "path_write" or second.access == "path_write":
        return not set(first.normalized_paths).intersection(second.normalized_paths)
    return True
