from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal

from ..execution.command_executor import CommandExecutor, CommandRequest
from .paths import Workspace


DiffScope = Literal["working", "staged", "all"]


@dataclass(frozen=True)
class GitDiffResult:
    files: list[str]
    text: str
    citations: list[dict]
    truncated: bool


class GitReader:
    def __init__(self, workspace: Workspace, executor: CommandExecutor | None = None) -> None:
        self.workspace = workspace
        self.executor = executor or CommandExecutor()

    async def _git(self, *arguments: str, timeout: float = 30):
        return await self.executor.run(
            CommandRequest(("git", "-C", str(self.workspace.root), *arguments), self.workspace.root, timeout)
        )

    async def status(self) -> dict:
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
                try:
                    paths.append(self.workspace.validate_relative(path))
                except ValueError:
                    pass
            index += 2 if "R" in status or "C" in status else 1
        return {"available": True, "changed_files": paths[:100], "truncated": len(paths) > 100}

    async def diff(self, scope: DiffScope, max_files: int) -> GitDiffResult:
        staged_options = [False, True] if scope == "all" else [scope == "staged"]
        files: list[str] = []
        for staged in staged_options:
            arguments = ["diff", "--name-only", "-z"]
            if staged:
                arguments.append("--cached")
            arguments.append("--")
            result = await self._git(*arguments)
            if result.exit_code != 0:
                raise ValueError(result.stderr.strip() or "无法读取 Git diff")
            for path in result.stdout.split("\x00"):
                if not path or path in files:
                    continue
                try:
                    files.append(self.workspace.validate_relative(path))
                except ValueError:
                    continue
        selected = files[:max_files]
        blocks: list[str] = []
        citations: list[dict] = []
        for path in selected:
            for staged in staged_options:
                arguments = ["diff", "--no-ext-diff", "--unified=3"]
                if staged:
                    arguments.append("--cached")
                arguments.extend(("--", path))
                result = await self._git(*arguments)
                if result.exit_code != 0 or not result.stdout:
                    continue
                text = result.stdout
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
        combined = "\n".join(blocks)
        max_chars = 120_000
        return GitDiffResult(
            selected,
            combined[:max_chars],
            citations,
            len(files) > max_files or len(combined) > max_chars,
        )
