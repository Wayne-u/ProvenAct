from __future__ import annotations

import json
from pathlib import Path

from bs4 import BeautifulSoup

from .chunking import CODE_EXTENSIONS, ParsedBlock, code_blocks, markdown_blocks


TEXT_EXTENSIONS = {".txt", ".csv"}
MARKUP_EXTENSIONS = {".md", ".markdown"}
HTML_EXTENSIONS = {".html", ".htm"}


def parse_document(path: Path, artifact_path: Path) -> list[ParsedBlock]:
    suffix = path.suffix.lower()
    if suffix in CODE_EXTENSIONS:
        return code_blocks(path, path.read_text(encoding="utf-8"))
    if suffix in MARKUP_EXTENSIONS:
        return markdown_blocks(path.read_text(encoding="utf-8"))
    if suffix in TEXT_EXTENSIONS:
        text = path.read_text(encoding="utf-8")
        return [ParsedBlock(text, section=path.name, locator=path.name)]
    if suffix in HTML_EXTENSIONS:
        return _html_blocks(path.read_text(encoding="utf-8"))
    return _docling_blocks(path, artifact_path)


def _html_blocks(html: str) -> list[ParsedBlock]:
    soup = BeautifulSoup(html, "html.parser")
    for node in soup(["script", "style", "noscript"]):
        node.decompose()
    section: str | None = soup.title.string.strip() if soup.title and soup.title.string else None
    blocks: list[ParsedBlock] = []
    for node in soup.find_all(["h1", "h2", "h3", "h4", "p", "pre", "table", "li"]):
        text = node.get_text(" ", strip=True)
        if not text:
            continue
        if node.name and node.name.startswith("h"):
            section = text
            continue
        kind = "table" if node.name == "table" else "code" if node.name == "pre" else "text"
        blocks.append(ParsedBlock(text, kind=kind, section=section, locator=section))
    return blocks


def _docling_blocks(path: Path, artifact_path: Path) -> list[ParsedBlock]:
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions, TableFormerMode
    from docling.document_converter import DocumentConverter, PdfFormatOption

    pdf_options = PdfPipelineOptions(
        do_ocr=True,
        do_table_structure=True,
        ocr_options=RapidOcrOptions(lang=["chinese"]),
    )
    pdf_options.table_structure_options.mode = TableFormerMode.ACCURATE
    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pdf_options)}
    )
    result = converter.convert(path)
    document = result.document
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    artifact_path.write_text(
        json.dumps(document.export_to_dict(), ensure_ascii=False, default=str), encoding="utf-8"
    )

    blocks: list[ParsedBlock] = []
    current_section: str | None = None
    for item, _level in document.iterate_items():
        label = str(getattr(item, "label", "text")).lower()
        text = getattr(item, "text", None)
        if "table" in label and hasattr(item, "export_to_markdown"):
            text = item.export_to_markdown(doc=document)
        if not text or not str(text).strip():
            continue
        text = str(text).strip()
        if "section_header" in label or label.endswith("title"):
            current_section = text
            continue
        page: int | None = None
        locator: str | None = current_section
        metadata: dict[str, object] = {"label": label}
        provenance = getattr(item, "prov", None) or []
        if provenance:
            prov = provenance[0]
            page = getattr(prov, "page_no", None)
            bbox = getattr(prov, "bbox", None)
            if bbox:
                metadata["bbox"] = str(bbox)
            if page is not None:
                locator = f"page:{page}"
        blocks.append(
            ParsedBlock(
                text=text,
                kind="table" if "table" in label else "text",
                section=current_section,
                page=page,
                locator=locator,
                metadata=metadata,
            )
        )
    if not blocks:
        raise ValueError(f"文档未解析出可索引内容: {path.name}")
    return blocks
