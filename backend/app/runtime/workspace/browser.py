from __future__ import annotations

import os
import string
from pathlib import Path

from .paths import (
    TRAVERSAL_EXCLUDED_DIRECTORIES,
    WorkspacePathError,
    _is_unc,
    is_fixed_drive,
)


def local_roots() -> list[str]:
    if os.name != "nt":
        return ["/"]
    return [
        f"{letter}:\\"
        for letter in string.ascii_uppercase
        if is_fixed_drive(Path(f"{letter}:\\"))
    ]


def browse_directories(value: str) -> dict[str, object]:
    requested = Path(value)
    if not requested.is_absolute() or _is_unc(requested):
        raise WorkspacePathError("浏览路径必须是本机绝对目录")
    if not is_fixed_drive(requested):
        raise WorkspacePathError("首版只支持本地固定磁盘")
    current = requested.resolve(strict=True)
    if not current.is_dir():
        raise WorkspacePathError("浏览路径不是目录")
    directories: list[dict[str, str]] = []
    try:
        children = sorted(current.iterdir(), key=lambda item: item.name.casefold())
    except OSError as exc:
        raise WorkspacePathError("目录不可访问") from exc
    for child in children:
        try:
            if (
                child.name.casefold() in TRAVERSAL_EXCLUDED_DIRECTORIES
                or child.is_symlink()
                or child.is_junction()
                or not child.is_dir()
            ):
                continue
        except OSError:
            continue
        directories.append({"name": child.name, "path": str(child)})
    parent = current.parent if current.parent != current else None
    return {
        "path": str(current),
        "parent": str(parent) if parent else None,
        "directories": directories,
    }
