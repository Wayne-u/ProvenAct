from __future__ import annotations

import difflib
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..execution.command_executor import CommandExecutor, CommandRequest
from ..execution.trusted_programs import resolve_trusted_executable
from .paths import Workspace, WorkspacePathError, read_text_file


DiffScope = Literal["working", "staged", "all"]

_GIT_STDERR_MAX = 500


def _git_error(stderr: str, fallback: str) -> ValueError:
    text = stderr.strip()
    if "not a git repository" in text.lower():
        return ValueError("当前工作区不是 git 仓库")
    if len(text) > _GIT_STDERR_MAX:
        text = f"{text[:_GIT_STDERR_MAX]} …"
    return ValueError(text or fallback)


@dataclass(frozen=True)
class GitDiffResult:
    files: list[str]
    text: str
    citations: list[dict]
    truncated: bool


class GitReader:
    def __init__(
        self,
        workspace: Workspace,
        executor: CommandExecutor | None = None,
        git_executable: Path | None = None,
    ) -> None:
        self.workspace = workspace
        self.executor = executor or CommandExecutor()
        self.git_executable = git_executable
        self.git_error = ""
        if self.git_executable is None:
            try:
                self.git_executable = resolve_trusted_executable(
                    "git",
                    forbidden_roots=(workspace.root,),
                )
            except (FileNotFoundError, PermissionError) as exc:
                self.git_error = str(exc)

    def _visible_relative(self, path: str) -> str | None:
        try:
            relative = self.workspace.validate_relative(path)
        except ValueError:
            return None
        return None if Workspace.is_traversal_excluded(relative) else relative

    async def _git(self, *arguments: str, timeout: float = 30):
        if self.git_executable is None:
            raise ValueError(self.git_error or "未找到可信 Git 可执行文件")
        safe_config = (
            "-c",
            "core.fsmonitor=false",
            "-c",
            f"core.hooksPath={os.devnull}",
        )
        return await self.executor.run(
            CommandRequest(
                (
                    str(self.git_executable),
                    *safe_config,
                    "-C",
                    str(self.workspace.root),
                    *arguments,
                ),
                self.workspace.root,
                timeout,
            )
        )

    async def status(self) -> dict:
        if self.git_executable is None:
            return {
                "available": False,
                "changed_files": [],
                "error": self.git_error or "未找到可信 Git 可执行文件",
            }
        result = await self._git("status", "--porcelain=v1", "-z", "--untracked-files=normal")
        if result.exit_code != 0:
            return {"available": False, "changed_files": [], "error": result.stderr.strip()}
        records = [item for item in result.stdout.split("\x00") if item]
        paths: list[str] = []
        index = 0
        while index < len(records):
            record = records[index]
            status = record[:2]
            path = record[3:] if len(record) > 3 else ""
            if path:
                relative = self._visible_relative(path)
                if relative:
                    paths.append(relative)
            index += 2 if "R" in status or "C" in status else 1
        return {"available": True, "changed_files": paths[:100], "truncated": len(paths) > 100}

    async def diff(self, scope: DiffScope, max_files: int) -> GitDiffResult:
        staged_options = [False, True] if scope == "all" else [scope == "staged"]
        files: list[str] = []
        for staged in staged_options:
            arguments = [
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--name-only",
                "-z",
            ]
            if staged:
                arguments.append("--cached")
            arguments.append("--")
            result = await self._git(*arguments)
            if result.exit_code != 0:
                raise _git_error(result.stderr, "无法读取 Git diff")
            for path in result.stdout.split("\x00"):
                if not path or path in files:
                    continue
                relative = self._visible_relative(path)
                if relative:
                    files.append(relative)
        untracked: set[str] = set()
        if scope in {"working", "all"}:
            result = await self._git(
                "ls-files",
                "--others",
                "--exclude-standard",
                "-z",
                "--",
            )
            if result.exit_code != 0:
                raise _git_error(result.stderr, "无法读取未跟踪文件")
            for path in result.stdout.split("\x00"):
                if not path:
                    continue
                relative = self._visible_relative(path)
                if not relative:
                    continue
                if relative not in files:
                    files.append(relative)
                untracked.add(relative)
        selected: list[str] = []
        blocks: list[str] = []
        citations: list[dict] = []
        for path in files:
            if len(selected) >= max_files:
                break
            if path in untracked:
                try:
                    source, content_hash = read_text_file(
                        self.workspace.resolve(path, require_file=True)
                    )
                except (OSError, WorkspacePathError):
                    continue
                text = "\n".join(
                    difflib.unified_diff(
                        [],
                        source.splitlines(),
                        fromfile=f"a/{path}",
                        tofile=f"b/{path}",
                        lineterm="",
                    )
                )
                selected.append(path)
                blocks.append(text)
                citations.append(
                    {
                        "source_type": "code",
                        "workspace_id": self.workspace.workspace_id,
                        "path": path,
                        "locator": "untracked file",
                        "excerpt": text[:900],
                        "content_hash": content_hash,
                    }
                )
                continue
            path_has_diff = False
            for staged in staged_options:
                arguments = [
                    "diff",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--unified=3",
                ]
                if staged:
                    arguments.append("--cached")
                arguments.extend(("--", path))
                result = await self._git(*arguments)
                if result.exit_code != 0 or not result.stdout:
                    continue
                text = result.stdout
                path_has_diff = True
                blocks.append(text)
                citations.append(
                    {
                        "source_type": "code",
                        "workspace_id": self.workspace.workspace_id,
                        "path": path,
                        "locator": "staged diff" if staged else "working tree diff",
                        "excerpt": text[:900],
                        "content_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    }
                )
            if path_has_diff:
                selected.append(path)
        combined = "\n".join(blocks)
        max_chars = 120_000
        return GitDiffResult(
            selected,
            combined[:max_chars],
            citations,
            len(selected) < len(files) or len(combined) > max_chars,
        )
