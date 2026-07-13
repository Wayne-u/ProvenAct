from __future__ import annotations

import ast
import hashlib
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tiktoken


CODE_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".java", ".go", ".rs", ".rlib",
    ".c", ".h", ".cpp", ".hpp", ".cc", ".cxx", ".c++", ".h++",
    ".cs", ".vb",
    ".rb", ".erb",
    ".php", ".phtml",
    ".swift",
    ".kt", ".kts",
    ".scala", ".sc",
    ".sh", ".bash", ".zsh", ".fish", ".ps1", ".bat", ".cmd",
    ".sql",
    ".json", ".jsonc", ".jsonl",
    ".yaml", ".yml",
    ".xml", ".xsl", ".xslt",
    ".toml",
    ".ini", ".cfg", ".conf", ".config",
    ".log",
    ".dockerfile", ".makefile", ".mk",
    ".cmake", ".cmake.in",
    ".graphql", ".gql",
    ".vue", ".svelte", ".astro",
    ".pl", ".pm",
    ".lua",
    ".r",
    ".m", ".mm",
}
_encoding = tiktoken.get_encoding("cl100k_base")
_namespace = uuid.UUID("ba239d31-4140-4ff1-972d-94c915f8a22f")


@dataclass
class ParsedBlock:
    text: str
    kind: str = "text"
    section: str | None = None
    page: int | None = None
    locator: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParentChunk:
    id: str
    document_id: str
    text: str
    heading_path: str
    content_kind: str
    page_start: int | None
    page_end: int | None
    line_start: int | None
    line_end: int | None
    locator: str
    metadata: dict[str, Any]


@dataclass
class ChildChunk:
    id: str
    parent_id: str
    document_id: str
    text: str
    embedding_text: str
    heading_path: str
    content_kind: str
    page_start: int | None
    page_end: int | None
    line_start: int | None
    line_end: int | None
    locator: str
    metadata: dict[str, Any]


@dataclass
class ChunkTree:
    parents: list[ParentChunk]
    children: list[ChildChunk]


def token_count(text: str) -> int:
    return len(_encoding.encode(text))


def truncate_tokens(text: str, limit: int) -> str:
    tokens = _encoding.encode(text)
    return text if len(tokens) <= limit else _encoding.decode(tokens[:limit]).strip()


def _token_windows(text: str, target: int, overlap: int) -> list[str]:
    tokens = _encoding.encode(text)
    if len(tokens) <= target:
        return [text.strip()] if text.strip() else []
    result: list[str] = []
    start = 0
    while start < len(tokens):
        end = min(start + target, len(tokens))
        value = _encoding.decode(tokens[start:end]).strip()
        if value:
            result.append(value)
        if end == len(tokens):
            break
        start = end - overlap
    return result


def _table_windows(text: str, target: int = 600) -> list[str]:
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 3 or "|" not in lines[0]:
        return _token_windows(text, target, 0)
    header = lines[:2]
    result: list[str] = []
    current = header.copy()
    for row in lines[2:]:
        candidate = "\n".join(current + [row])
        if len(current) > 2 and token_count(candidate) > target:
            result.append("\n".join(current))
            current = header + [row]
        else:
            current.append(row)
    if len(current) > 2:
        result.append("\n".join(current))
    return result or [text]


def _stable_id(*parts: str) -> str:
    return str(uuid.uuid5(_namespace, "|".join(parts)))


def build_chunk_tree(document_id: str, document_name: str, blocks: list[ParsedBlock]) -> ChunkTree:
    grouped: list[list[ParsedBlock]] = []
    current: list[ParsedBlock] = []
    current_tokens = 0
    for block in blocks:
        size = token_count(block.text)
        standalone = block.kind == "table"
        same_code_parent = bool(
            current
            and block.kind == "code"
            and current[0].kind == "code"
            and block.section == current[0].section
        )
        if current and (
            standalone
            or current[0].kind == "table"
            or block.section != current[0].section
            or (current_tokens + size > 1800 and not same_code_parent)
        ):
            grouped.append(current)
            current = []
            current_tokens = 0
        current.append(block)
        current_tokens += size
        if standalone:
            grouped.append(current)
            current = []
            current_tokens = 0
    if current:
        grouped.append(current)

    parents: list[ParentChunk] = []
    children: list[ChildChunk] = []
    for parent_index, group in enumerate(grouped):
        first = group[0]
        text = "\n\n".join(item.text.strip() for item in group if item.text.strip())
        if not text:
            continue
        heading = first.section or document_name
        pages = [item.page for item in group if item.page is not None]
        line_starts = [
            int(item.metadata["line_start"]) for item in group if item.metadata.get("line_start")
        ]
        line_ends = [
            int(item.metadata["line_end"]) for item in group if item.metadata.get("line_end")
        ]
        kind = first.kind
        locator = first.locator or heading
        digest = hashlib.sha1(text.encode("utf-8"), usedforsecurity=False).hexdigest()
        parent_id = _stable_id(document_id, str(parent_index), locator, digest)
        parent = ParentChunk(
            id=parent_id,
            document_id=document_id,
            text=text,
            heading_path=heading,
            content_kind=kind,
            page_start=min(pages) if pages else None,
            page_end=max(pages) if pages else None,
            line_start=min(line_starts) if line_starts else None,
            line_end=max(line_ends) if line_ends else None,
            locator=locator,
            metadata=dict(first.metadata),
        )
        parents.append(parent)
        if kind == "code":
            sources = [
                (window, item) for item in group for window in _token_windows(item.text, 350, 50)
            ]
        else:
            windows = _table_windows(text) if kind == "table" else _token_windows(text, 350, 50)
            sources = [(window, first) for window in windows]
        for child_index, (child_text, source) in enumerate(sources):
            child_id = _stable_id(
                parent_id,
                str(child_index),
                hashlib.sha1(child_text.encode(), usedforsecurity=False).hexdigest(),
            )
            children.append(
                ChildChunk(
                    id=child_id,
                    parent_id=parent_id,
                    document_id=document_id,
                    text=child_text,
                    embedding_text=f"文档：{document_name}\n位置：{heading}\n{child_text}",
                    heading_path=heading,
                    content_kind=kind,
                    page_start=source.page or parent.page_start,
                    page_end=source.page or parent.page_end,
                    line_start=int(source.metadata["line_start"])
                    if source.metadata.get("line_start")
                    else parent.line_start,
                    line_end=int(source.metadata["line_end"])
                    if source.metadata.get("line_end")
                    else parent.line_end,
                    locator=source.locator or locator,
                    metadata=dict(source.metadata),
                )
            )
    return ChunkTree(parents=parents, children=children)


def markdown_blocks(text: str) -> list[ParsedBlock]:
    blocks: list[ParsedBlock] = []
    headings: list[tuple[int, str]] = []
    current: list[str] = []

    def flush() -> None:
        if current:
            value = "\n".join(current).strip()
            if value:
                path = " / ".join(item[1] for item in headings)
                blocks.append(ParsedBlock(value, section=path or None, locator=path or None))
            current.clear()

    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if (
            line.strip().startswith("|")
            and index + 1 < len(lines)
            and re.match(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+", lines[index + 1])
        ):
            flush()
            table_lines = [line, lines[index + 1]]
            index += 2
            while index < len(lines) and lines[index].strip().startswith("|"):
                table_lines.append(lines[index])
                index += 1
            rows = [
                [cell.strip() for cell in item.strip().strip("|").split("|")]
                for item in [table_lines[0], *table_lines[2:]]
            ]
            path = " / ".join(item[1] for item in headings)
            blocks.append(
                ParsedBlock(
                    "\n".join(table_lines),
                    kind="table",
                    section=path or None,
                    locator=path or None,
                    metadata={"table_json": {"columns": rows[0], "data": rows[1:]}},
                )
            )
            continue
        match = re.match(r"^(#{1,6})\s+(.+)$", line)
        if match:
            flush()
            level = len(match.group(1))
            headings[:] = [item for item in headings if item[0] < level]
            headings.append((level, match.group(2).strip()))
        else:
            current.append(line)
        index += 1
    flush()
    return blocks


def code_blocks(path: Path, text: str) -> list[ParsedBlock]:
    if path.suffix.lower() == ".py":
        return _python_code_blocks(path, text)
    pattern = re.compile(
        r"(?m)^(?:export\s+)?(?:async\s+)?(?:class|interface|function|fn|func|public\s+class)\s+([A-Za-z_$][\w$]*)"
    )
    matches = list(pattern.finditer(text))
    lines = text.splitlines()
    if not matches:
        return [
            ParsedBlock(
                text,
                kind="code",
                section=path.as_posix(),
                locator=path.as_posix(),
                metadata={
                    "language": path.suffix.lstrip("."),
                    "line_start": 1,
                    "line_end": len(lines),
                },
            )
        ]
    result: list[ParsedBlock] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        line_start = text.count("\n", 0, match.start()) + 1
        line_end = text.count("\n", 0, end) + 1
        name = match.group(1)
        result.append(
            ParsedBlock(
                text[match.start() : end],
                kind="code",
                section=f"{path.as_posix()} / {name}",
                locator=f"{path.as_posix()}:L{line_start}",
                metadata={
                    "language": path.suffix.lstrip("."),
                    "symbol": name,
                    "line_start": line_start,
                    "line_end": line_end,
                },
            )
        )
    return result


def _python_code_blocks(path: Path, text: str) -> list[ParsedBlock]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [ParsedBlock(text, kind="code", section=path.as_posix(), locator=path.as_posix())]
    lines = text.splitlines()
    nodes = [
        node
        for node in tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    result: list[ParsedBlock] = []
    first_line = min((node.lineno for node in nodes), default=len(lines) + 1)
    if first_line > 1 and "\n".join(lines[: first_line - 1]).strip():
        result.append(
            ParsedBlock(
                "\n".join(lines[: first_line - 1]),
                kind="code",
                section=f"{path.as_posix()} / module",
                locator=f"{path.as_posix()}:L1",
                metadata={"language": "python", "line_start": 1, "line_end": first_line - 1},
            )
        )
    for node in nodes:
        if isinstance(node, ast.ClassDef):
            methods = [
                item
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            if methods:
                header_end = methods[0].lineno - 1
                header = "\n".join(lines[node.lineno - 1 : header_end]).rstrip()
                if header:
                    result.append(
                        ParsedBlock(
                            header,
                            kind="code",
                            section=f"{path.as_posix()} / {node.name}",
                            locator=f"{path.as_posix()}:L{node.lineno}",
                            metadata={
                                "language": "python",
                                "symbol": node.name,
                                "line_start": node.lineno,
                                "line_end": header_end,
                            },
                        )
                    )
                for method in methods:
                    end = getattr(method, "end_lineno", method.lineno)
                    result.append(
                        ParsedBlock(
                            "\n".join(lines[method.lineno - 1 : end]),
                            kind="code",
                            section=f"{path.as_posix()} / {node.name}",
                            locator=f"{path.as_posix()}:L{method.lineno}",
                            metadata={
                                "language": "python",
                                "symbol": method.name,
                                "line_start": method.lineno,
                                "line_end": end,
                            },
                        )
                    )
                continue
        end = getattr(node, "end_lineno", node.lineno)
        parent_name = (
            "module" if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else node.name
        )
        result.append(
            ParsedBlock(
                "\n".join(lines[node.lineno - 1 : end]),
                kind="code",
                section=f"{path.as_posix()} / {parent_name}",
                locator=f"{path.as_posix()}:L{node.lineno}",
                metadata={
                    "language": "python",
                    "symbol": node.name,
                    "line_start": node.lineno,
                    "line_end": end,
                },
            )
        )
    return result or [ParsedBlock(text, kind="code", section=path.as_posix())]
