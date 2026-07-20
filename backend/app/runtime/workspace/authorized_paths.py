from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from ..tools.contracts import ToolContext
from .paths import Workspace, WorkspacePathError


@dataclass(frozen=True)
class ToolPathBinding:
    workspace: Workspace
    relative: str
    display: str
    target: Path
    external: bool


def _authorized_external_target(
    context: ToolContext,
    raw: str,
    *,
    write: bool,
) -> Path:
    try:
        target = Path(raw).expanduser().resolve(strict=False)
    except OSError as exc:
        raise WorkspacePathError("外部路径不存在或不可访问") from exc
    expected = os.path.normcase(target.as_posix())
    authorized = any(
        os.path.normcase(str(item.get("resolved") or "")) == expected
        and bool(item.get("write")) == write
        for item in context.preflight.get("external_paths") or []
        if isinstance(item, dict)
    )
    if not authorized:
        raise WorkspacePathError("外部路径缺少本次调用的有效审批")
    return target


def _existing_scope(target: Path) -> Path:
    current = target if target.is_dir() else target.parent
    while not current.exists() and current != current.parent:
        current = current.parent
    if not current.is_dir():
        raise WorkspacePathError("外部路径没有可用的父目录")
    return current


def bind_file_path(
    workspace: Workspace,
    context: ToolContext,
    raw: str,
    *,
    write: bool,
) -> ToolPathBinding:
    expanded = Path(raw).expanduser()
    if not expanded.is_absolute():
        relative = workspace.validate_relative(raw)
        target = (workspace.root / Path(relative)).resolve(strict=False)
        return ToolPathBinding(workspace, relative, relative, target, False)
    target = _authorized_external_target(context, raw, write=write)
    scope = Workspace.open(str(_existing_scope(target)))
    relative = target.relative_to(scope.root).as_posix()
    return ToolPathBinding(scope, relative, target.as_posix(), target, True)


def bind_search_path(
    workspace: Workspace,
    context: ToolContext,
    raw: str,
) -> ToolPathBinding:
    expanded = Path(raw).expanduser()
    if not expanded.is_absolute():
        relative = workspace.validate_relative(raw)
        target = workspace.resolve(relative)
        return ToolPathBinding(workspace, relative, relative, target, False)
    target = _authorized_external_target(context, raw, write=False)
    if not target.exists():
        raise WorkspacePathError("外部搜索路径不存在")
    scope = Workspace.open(str(target if target.is_dir() else target.parent))
    relative = "." if target.is_dir() else target.name
    return ToolPathBinding(scope, relative, target.as_posix(), target, True)


def bind_edit_paths(
    workspace: Workspace,
    context: ToolContext,
    paths: list[str],
) -> tuple[Workspace, list[str], dict[str, str]]:
    absolute = [Path(path).expanduser().is_absolute() for path in paths]
    if not any(absolute):
        relative = [workspace.validate_relative(path) for path in paths]
        return workspace, relative, {
            path.casefold(): path for path in relative
        }
    if not all(absolute):
        raise WorkspacePathError("同一次 edit_file 不能混合项目内路径和外部路径")
    targets = [
        _authorized_external_target(context, path, write=True) for path in paths
    ]
    common = Path(os.path.commonpath([str(target.parent) for target in targets]))
    scope = Workspace.open(str(_existing_scope(common)))
    relative = [target.relative_to(scope.root).as_posix() for target in targets]
    display = {
        item.casefold(): target.as_posix()
        for item, target in zip(relative, targets, strict=True)
    }
    return scope, relative, display
