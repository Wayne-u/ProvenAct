from __future__ import annotations

import json
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

from ...ingestion.chunking import ParsedBlock, markdown_blocks, token_count
from ...ingestion.html_parsing import html_blocks


class WebContentError(ValueError):
    pass


@dataclass(frozen=True)
class WebSection:
    locator: str
    heading: str
    text: str


@dataclass(frozen=True)
class ParsedWebContent:
    title: str
    sections: tuple[WebSection, ...]
    text: str
    page_count: int | None = None
    scanned_pdf: bool = False


def _charset(content_type: str) -> str:
    match = re.search(r"(?i)(?:^|;)\s*charset=([A-Za-z0-9._-]+)", content_type)
    return match.group(1) if match else "utf-8"


def _decode(content: bytes, content_type: str) -> str:
    encoding = _charset(content_type)
    try:
        return content.decode(encoding)
    except (LookupError, UnicodeDecodeError) as exc:
        raise WebContentError(f"网页文本不是有效的 {encoding} 编码") from exc


def _block_text(block: ParsedBlock) -> str:
    if block.kind == "code":
        return f"```\n{block.text.strip()}\n```"
    return block.text.strip()


def _sections_from_blocks(blocks: list[ParsedBlock], fallback: str) -> tuple[WebSection, ...]:
    grouped: list[WebSection] = []
    heading = ""
    locator = ""
    buffer: list[str] = []

    def flush() -> None:
        nonlocal buffer
        text = "\n\n".join(item for item in buffer if item).strip()
        if text:
            grouped.append(
                WebSection(
                    locator=locator or heading or fallback,
                    heading=heading,
                    text=text,
                )
            )
        buffer = []

    for block in blocks:
        next_heading = block.section or fallback
        next_locator = block.locator or next_heading
        if buffer and (next_heading != heading or next_locator != locator):
            flush()
        heading = next_heading
        locator = next_locator
        text = _block_text(block)
        if text:
            buffer.append(text)
    flush()
    expanded: list[WebSection] = []
    for section in grouped:
        paragraphs = section.text.split("\n\n")
        chunks: list[str] = []
        buffer = ""
        for paragraph in paragraphs:
            pieces = [
                paragraph[offset : offset + 4_000]
                for offset in range(0, len(paragraph), 4_000)
            ] or [""]
            for piece in pieces:
                candidate = f"{buffer}\n\n{piece}".strip() if buffer else piece
                if buffer and len(candidate) > 4_000:
                    chunks.append(buffer)
                    buffer = piece
                else:
                    buffer = candidate
        if buffer:
            chunks.append(buffer)
        for index, text in enumerate(chunks, start=1):
            expanded.append(
                WebSection(
                    locator=(
                        section.locator
                        if len(chunks) == 1
                        else f"{section.locator}:part:{index}"
                    ),
                    heading=section.heading,
                    text=text,
                )
            )
    return tuple(expanded)


def _render_sections(title: str, sections: tuple[WebSection, ...]) -> str:
    output = [f"# {title}"]
    last_heading = ""
    for section in sections:
        if section.heading and section.heading != last_heading and section.heading != title:
            output.append(f"## {section.heading}")
            last_heading = section.heading
        output.append(section.text)
    return "\n\n".join(item for item in output if item).strip()


def _html(content: bytes, content_type: str, fallback_title: str) -> ParsedWebContent:
    text = _decode(content, content_type)
    soup = BeautifulSoup(text, "html.parser")
    title = (
        soup.title.get_text(" ", strip=True)
        if soup.title and soup.title.get_text(" ", strip=True)
        else fallback_title
    )
    sections = _sections_from_blocks(html_blocks(text), title)
    if not sections:
        raise WebContentError("网页没有可提取的正文")
    return ParsedWebContent(title, sections, _render_sections(title, sections))


def _markdown(content: bytes, content_type: str, fallback_title: str) -> ParsedWebContent:
    blocks = markdown_blocks(_decode(content, content_type))
    sections = _sections_from_blocks(blocks, fallback_title)
    if not sections:
        raise WebContentError("网页没有可提取的正文")
    return ParsedWebContent(
        fallback_title,
        sections,
        _render_sections(fallback_title, sections),
    )


def _plain(content: bytes, content_type: str, fallback_title: str) -> ParsedWebContent:
    text = _decode(content, content_type).strip()
    if not text:
        raise WebContentError("网页没有可提取的正文")
    section = WebSection(fallback_title, fallback_title, text)
    return ParsedWebContent(fallback_title, (section,), _render_sections(fallback_title, (section,)))


def _json(content: bytes, content_type: str, fallback_title: str) -> ParsedWebContent:
    try:
        value = json.loads(_decode(content, content_type))
    except json.JSONDecodeError as exc:
        raise WebContentError("网页返回了无效 JSON") from exc
    text = json.dumps(value, ensure_ascii=False, indent=2)
    section = WebSection(fallback_title, fallback_title, f"```json\n{text}\n```")
    return ParsedWebContent(fallback_title, (section,), _render_sections(fallback_title, (section,)))


def _pdf(content: bytes, fallback_title: str) -> ParsedWebContent:
    import pypdfium2

    try:
        document = pypdfium2.PdfDocument(content)
    except Exception as exc:
        raise WebContentError("PDF 文件结构无效") from exc
    try:
        sections: list[WebSection] = []
        total_text = 0
        page_count = len(document)
        for index in range(page_count):
            page = document[index]
            try:
                text_page = page.get_textpage()
                try:
                    text = text_page.get_text_range().strip()
                finally:
                    text_page.close()
            finally:
                page.close()
            total_text += len("".join(text.split()))
            if text:
                page_number = index + 1
                sections.append(
                    WebSection(f"page:{page_number}", f"第 {page_number} 页", text)
                )
    finally:
        document.close()
    if total_text < 40:
        return ParsedWebContent(
            fallback_title,
            (),
            "",
            page_count=page_count,
            scanned_pdf=True,
        )
    result = tuple(sections)
    return ParsedWebContent(
        fallback_title,
        result,
        _render_sections(fallback_title, result),
        page_count=page_count,
    )


def parse_web_content(
    content: bytes,
    *,
    mime_type: str,
    content_type: str,
    fallback_title: str,
) -> ParsedWebContent:
    if mime_type in {"text/html", "application/xhtml+xml"}:
        return _html(content, content_type, fallback_title)
    if mime_type in {"text/markdown", "text/x-markdown"}:
        return _markdown(content, content_type, fallback_title)
    if mime_type == "text/plain":
        return _plain(content, content_type, fallback_title)
    if mime_type == "application/json":
        return _json(content, content_type, fallback_title)
    if mime_type == "application/pdf":
        return _pdf(content, fallback_title)
    raise WebContentError(f"不支持的网页内容类型（{mime_type}）")


def _objective_terms(objective: str) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            term.casefold()
            for term in re.findall(r"[\w\u4e00-\u9fff]{2,}", objective)
        )
    )


def _fit_text(text: str, max_tokens: int) -> str:
    if token_count(text) <= max_tokens:
        return text
    low, high, best = 0, len(text), ""
    while low <= high:
        middle = (low + high) // 2
        candidate = text[:middle]
        if token_count(candidate) <= max_tokens:
            best = candidate
            low = middle + 1
        else:
            high = middle - 1
    boundary = max(best.rfind("\n\n"), best.rfind("\n"))
    return (best[:boundary] if boundary > 0 else best).rstrip()


def select_web_excerpt(
    parsed: ParsedWebContent,
    objective: str,
    *,
    max_tokens: int,
) -> tuple[str, tuple[WebSection, ...]]:
    terms = _objective_terms(objective)
    ranked = list(enumerate(parsed.sections))
    if terms:
        def relevance(item: tuple[int, WebSection]) -> tuple[int, int]:
            index, section = item
            body = section.text.casefold()
            heading = section.heading.casefold()
            score = sum(body.count(term) + 3 * heading.count(term) for term in terms)
            return -score, index

        ranked.sort(
            key=relevance
        )
    selected: list[WebSection] = []
    for _, section in ranked:
        candidate = _render_sections(parsed.title, tuple([*selected, section]))
        if selected and token_count(candidate) > max_tokens:
            continue
        selected.append(section)
        if token_count(candidate) >= max_tokens:
            break
    chosen = tuple(selected or parsed.sections[:1])
    return _fit_text(_render_sections(parsed.title, chosen), max_tokens), chosen
