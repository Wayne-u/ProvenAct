from __future__ import annotations

import ast
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tiktoken


CODE_EXTENSIONS = {".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".go", ".rs"}


@dataclass
class ParsedBlock:
    text: str
    kind: str = "text"
    section: str | None = None
    page: int | None = None
    locator: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Chunk:
    id: str
    text: str
    section: str | None
    page: int | None
    locator: str | None
    metadata: dict[str, Any]


_encoding = tiktoken.get_encoding("cl100k_base")


def token_count(text: str) -> int:
    return len(_encoding.encode(text))


def split_tokens(text: str, target: int = 512, overlap: int = 64) -> list[str]:
    tokens = _encoding.encode(text)
    if len(tokens) <= target:
        return [text.strip()] if text.strip() else []
    parts: list[str] = []
    start = 0
    while start < len(tokens):
        end = min(start + target, len(tokens))
        part = _encoding.decode(tokens[start:end]).strip()
        if part:
            parts.append(part)
        if end == len(tokens):
            break
        start = end - overlap
    return parts


def chunk_blocks(blocks: list[ParsedBlock], target: int = 512, overlap: int = 64) -> list[Chunk]:
    chunks: list[Chunk] = []
    buffer: list[ParsedBlock] = []
    size = 0

    def flush() -> None:
        nonlocal buffer, size
        if not buffer:
            return
        text = "\n\n".join(block.text for block in buffer).strip()
        first = buffer[0]
        metadata = dict(first.metadata)
        for piece in split_tokens(text, target, overlap):
            chunks.append(
                Chunk(
                    id=str(uuid.uuid4()),
                    text=piece,
                    section=first.section,
                    page=first.page,
                    locator=first.locator,
                    metadata=metadata,
                )
            )
        buffer = []
        size = 0

    for block in blocks:
        block_size = token_count(block.text)
        if block.kind in {"table", "code"} or block_size >= target:
            flush()
            for piece in split_tokens(
                block.text, 1200 if block.kind == "table" else target, overlap
            ):
                chunks.append(
                    Chunk(
                        id=str(uuid.uuid4()),
                        text=piece,
                        section=block.section,
                        page=block.page,
                        locator=block.locator,
                        metadata=block.metadata,
                    )
                )
            continue
        if buffer and (size + block_size > target or block.section != buffer[0].section):
            flush()
        buffer.append(block)
        size += block_size
    flush()
    return chunks


def markdown_blocks(text: str) -> list[ParsedBlock]:
    blocks: list[ParsedBlock] = []
    section: str | None = None
    current: list[str] = []

    def flush() -> None:
        if current:
            value = "\n".join(current).strip()
            if value:
                blocks.append(ParsedBlock(value, section=section, locator=section))
            current.clear()

    for line in text.splitlines():
        match = re.match(r"^(#{1,6})\s+(.+)$", line)
        if match:
            flush()
            section = match.group(2).strip()
            current.append(line)
        else:
            current.append(line)
    flush()
    return blocks


def code_blocks(path: Path, text: str) -> list[ParsedBlock]:
    if path.suffix.lower() == ".py":
        return _python_code_blocks(text)
    pattern = re.compile(
        r"(?m)^(?:export\s+)?(?:async\s+)?(?:class|interface|function|fn|func|public\s+class)\s+([A-Za-z_$][\w$]*)"
    )
    matches = list(pattern.finditer(text))
    if not matches:
        return [ParsedBlock(text, kind="code", section=path.name, locator=path.name)]
    blocks: list[ParsedBlock] = []
    if matches[0].start() > 0 and text[: matches[0].start()].strip():
        blocks.append(ParsedBlock(text[: matches[0].start()], kind="code", section=path.name))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        name = match.group(1)
        blocks.append(
            ParsedBlock(
                text[match.start() : end], kind="code", section=name, locator=f"symbol:{name}"
            )
        )
    return blocks


def _python_code_blocks(text: str) -> list[ParsedBlock]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [ParsedBlock(text, kind="code", section="Python source")]
    lines = text.splitlines()
    nodes = [
        node
        for node in tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    if not nodes:
        return [ParsedBlock(text, kind="code", section="Python source")]
    result: list[ParsedBlock] = []
    for node in nodes:
        end = getattr(node, "end_lineno", node.lineno)
        result.append(
            ParsedBlock(
                "\n".join(lines[node.lineno - 1 : end]),
                kind="code",
                section=node.name,
                locator=f"line:{node.lineno}",
            )
        )
    return result
