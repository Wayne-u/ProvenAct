from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from .paths import (
    TRAVERSAL_EXCLUDED_DIRECTORIES,
    Workspace,
    WorkspacePathError,
    read_text_file,
)


MANIFESTS = {
    "pyproject.toml": "python",
    "pytest.ini": "python",
    "package.json": "node",
    "CMakeLists.txt": "cmake",
}
MANIFEST_PRIORITY = {name: index for index, name in enumerate(MANIFESTS)}


def _safe_directories(root: str, names: list[str]) -> list[str]:
    result = []
    for name in names:
        path = Path(root) / name
        if name.casefold() in TRAVERSAL_EXCLUDED_DIRECTORIES:
            continue
        try:
            if path.is_symlink() or path.is_junction():
                continue
        except OSError:
            continue
        result.append(name)
    return result


def _code_citation(
    workspace: Workspace,
    path: str,
    start_line: int,
    end_line: int,
    excerpt: str,
    content_hash: str,
) -> dict[str, Any]:
    return {
        "source_type": "code",
        "workspace_id": workspace.workspace_id,
        "path": path,
        "start_line": start_line,
        "end_line": end_line,
        "locator": f"L{start_line}-L{end_line}",
        "excerpt": excerpt[:900],
        "content_hash": content_hash,
    }


class WorkspaceReader:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    def inspect(self) -> dict[str, Any]:
        top_level: list[dict[str, str]] = []
        for item in sorted(self.workspace.root.iterdir(), key=lambda value: value.name.casefold()):
            if Workspace.is_sensitive(item.name) or item.is_symlink() or item.is_junction():
                continue
            top_level.append({"name": item.name, "kind": "directory" if item.is_dir() else "file"})
            if len(top_level) >= 120:
                break
        projects: dict[tuple[str, str], dict[str, str]] = {}
        for root, directories, files in os.walk(self.workspace.root, followlinks=False):
            relative_root = Path(root).relative_to(self.workspace.root)
            if len(relative_root.parts) >= 4:
                directories[:] = []
            else:
                directories[:] = _safe_directories(root, directories)
            for filename in sorted(files, key=str.casefold):
                project_type = MANIFESTS.get(filename)
                if not project_type:
                    continue
                relative = relative_root.as_posix() if relative_root.parts else "."
                candidate = {
                    "path": relative,
                    "type": project_type,
                    "manifest": (relative_root / filename).as_posix(),
                }
                key = (relative, project_type)
                current = projects.get(key)
                if not current or MANIFEST_PRIORITY[filename] < MANIFEST_PRIORITY[
                    Path(current["manifest"]).name
                ]:
                    projects[key] = candidate
        return {
            "workspace": self.workspace.root.name,
            "workspace_id": self.workspace.workspace_id,
            "git_repository": (self.workspace.root / ".git").is_dir(),
            "top_level": top_level,
            "projects": sorted(projects.values(), key=lambda item: (item["path"], item["type"])),
        }

    def find_files(self, relative: str, glob: str, max_results: int) -> dict[str, Any]:
        if Workspace.is_traversal_excluded(relative):
            raise WorkspacePathError("查找路径已被项目遍历策略排除")
        base = self.workspace.resolve(relative)
        if not base.is_dir() and not base.is_file():
            raise WorkspacePathError("查找路径必须是文件或目录")
        candidates: list[Path] = []
        if base.is_file():
            candidates.append(base)
        else:
            for root, directories, files in os.walk(base, followlinks=False):
                directories[:] = _safe_directories(root, directories)
                candidates.extend(
                    Path(root) / filename
                    for filename in sorted(files, key=str.casefold)
                )
        matches = []
        for path in candidates:
            project_path = self.workspace.relative(path)
            search_path = path.relative_to(base).as_posix() if base.is_dir() else path.name
            if Workspace.is_sensitive(project_path) or not (
                fnmatch.fnmatch(search_path, glob)
                or fnmatch.fnmatch(path.name, glob)
            ):
                continue
            matches.append(project_path)
            if len(matches) > max_results:
                break
        return {
            "paths": matches[:max_results],
            "truncated": len(matches) > max_results,
        }

    def read(self, relative: str, start_line: int, end_line: int | None) -> dict[str, Any]:
        path = self.workspace.resolve(relative, require_file=True)
        text, content_hash = read_text_file(path)
        lines = text.splitlines(keepends=True)
        if start_line > max(1, len(lines)):
            raise WorkspacePathError("start_line 超出文件范围")
        line_total = max(1, len(lines))
        final_line = min(
            line_total,
            end_line or min(start_line + 399, line_total),
        )
        if final_line < start_line:
            raise WorkspacePathError("end_line 不能小于 start_line")
        excerpt = "".join(lines[start_line - 1 : final_line])
        if excerpt.endswith("\r\n"):
            excerpt = excerpt[:-2]
        elif excerpt.endswith(("\r", "\n")):
            excerpt = excerpt[:-1]
        citation = _code_citation(
            self.workspace,
            self.workspace.relative(path),
            start_line,
            final_line,
            excerpt,
            content_hash,
        )
        return {
            "path": citation["path"],
            "start_line": start_line,
            "end_line": final_line,
            "total_lines": line_total,
            "has_more": final_line < line_total,
            "content": excerpt,
            "content_hash": content_hash,
            "citation": citation,
        }

    def search(
        self,
        query: str,
        relative: str,
        *,
        regex: bool,
        glob: str,
        max_results: int,
    ) -> dict[str, Any]:
        if Workspace.is_traversal_excluded(relative):
            raise WorkspacePathError("搜索路径已被项目遍历策略排除")
        base = self.workspace.resolve(relative)
        if not base.is_dir() and not base.is_file():
            raise WorkspacePathError("搜索路径必须是文件或目录")
        pattern = re.compile(query if regex else re.escape(query), re.IGNORECASE)
        matches: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        dependencies: list[tuple[str, str]] = []

        def search_file(path: Path) -> bool:
            relative_path = self.workspace.relative(path)
            if Workspace.is_sensitive(relative_path):
                return False
            try:
                text, content_hash = read_text_file(
                    self.workspace.resolve(relative_path, require_file=True)
                )
            except WorkspacePathError:
                return False
            dependencies.append((relative_path, content_hash))
            lines = text.splitlines()
            for line_number, line in enumerate(lines, 1):
                if not pattern.search(line):
                    continue
                start = max(1, line_number - 2)
                end = min(len(lines), line_number + 2)
                excerpt = "\n".join(lines[start - 1 : end])
                citations.append(
                    _code_citation(
                        self.workspace,
                        relative_path,
                        start,
                        end,
                        excerpt,
                        content_hash,
                    )
                )
                matches.append(
                    {"path": relative_path, "line": line_number, "excerpt": excerpt}
                )
                if len(matches) >= max_results:
                    return True
            return False

        if base.is_file():
            search_file(base)
        else:
            stopped = False
            for root, directories, files in os.walk(base, followlinks=False):
                directories[:] = _safe_directories(root, directories)
                for filename in files:
                    if not fnmatch.fnmatch(filename, glob):
                        continue
                    if search_file(Path(root) / filename):
                        stopped = True
                        break
                if stopped:
                    break
        dependency_payload = json.dumps(
            sorted(dependencies, key=lambda item: item[0].casefold()),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return {
            "query": query,
            "path": relative,
            "matches": matches,
            "citations": citations,
            "dependency_hash": hashlib.sha256(
                dependency_payload.encode("utf-8")
            ).hexdigest(),
        }
