from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import uuid
from functools import lru_cache
from pathlib import Path

from bs4 import BeautifulSoup

from .chunking import CODE_EXTENSIONS, ParsedBlock, code_blocks, markdown_blocks
from .config import get_settings


TEXT_EXTENSIONS = {".txt", ".csv"}
MARKUP_EXTENSIONS = {".md", ".markdown"}
HTML_EXTENSIONS = {".html", ".htm"}
settings = get_settings()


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
    if suffix == ".pdf" and not _needs_ocr(path):
        return _pdf_text_blocks(path)
    return _docling_blocks(path, artifact_path)


def parse_document_isolated(path: Path, artifact_path: Path) -> list[ParsedBlock]:
    if (
        path.suffix.lower()
        in CODE_EXTENSIONS | TEXT_EXTENSIONS | MARKUP_EXTENSIONS | HTML_EXTENSIONS
    ):
        return parse_document(path, artifact_path)
    if path.suffix.lower() == ".pdf" and not _needs_ocr(path):
        return _pdf_text_blocks(path)
    output = artifact_path.with_suffix(".blocks.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    log_path = settings.log_dir / "parsing.log"
    with log_path.open("a", encoding="utf-8") as log:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "app.parsing_worker",
                str(path),
                str(artifact_path),
                str(output),
            ],
            cwd=Path(__file__).resolve().parent.parent,
            stdout=log,
            stderr=log,
            check=False,
        )
    if not output.is_file():
        raise RuntimeError("文档解析子进程异常退出")
    payload = json.loads(output.read_text(encoding="utf-8"))
    output.unlink(missing_ok=True)
    if error := payload.get("error"):
        raise RuntimeError(error)
    return [ParsedBlock(**item) for item in payload["blocks"]]


def _html_blocks(html: str) -> list[ParsedBlock]:
    embedded_blocks = _embedded_html_blocks(html)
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
    return embedded_blocks + blocks


def _embedded_html_blocks(html: str) -> list[ParsedBlock]:
    blocks: list[ParsedBlock] = []
    detail_match = re.search(
        r"window\.__detail_data__\s*=\s*(\"(?:\\.|[^\"\\])*\")",
        html,
        flags=re.DOTALL,
    )
    if detail_match:
        try:
            detail = json.loads(json.loads(detail_match.group(1)))
            readme = detail.get("ReadMeContent") or ""
            if readme.strip():
                blocks.extend(markdown_blocks(readme))
            metadata = [
                f"模型：{detail.get('Name') or detail.get('Path') or ''}",
                f"架构：{', '.join(detail.get('Architectures') or [])}",
                f"基础模型：{', '.join(detail.get('BaseModel') or [])}",
                f"许可证：{detail.get('License') or ''}",
            ]
            text = "\n".join(item for item in metadata if not item.endswith("："))
            if text:
                blocks.insert(0, ParsedBlock(text, section="模型元数据", locator="模型元数据"))
        except (json.JSONDecodeError, TypeError):
            pass
    return blocks


def _needs_ocr(path: Path) -> bool:
    import pypdfium2

    document = pypdfium2.PdfDocument(path)
    sample_count = min(len(document), 8)
    if not sample_count:
        return False
    sparse_pages = 0
    for index in range(sample_count):
        text = document[index].get_textpage().get_text_range()
        if len("".join(text.split())) < 40:
            sparse_pages += 1
    return sparse_pages > sample_count / 2


def _pdf_text_blocks(path: Path) -> list[ParsedBlock]:
    import pypdfium2

    document = pypdfium2.PdfDocument(path)
    blocks = []
    for index in range(len(document)):
        text = document[index].get_textpage().get_text_range().strip()
        if text:
            page = index + 1
            blocks.append(
                ParsedBlock(
                    text=text,
                    section=f"第 {page} 页",
                    page=page,
                    locator=f"page:{page}",
                )
            )
    if not blocks:
        raise ValueError(f"PDF 没有可提取文本: {path.name}")
    return blocks


@lru_cache
def _document_converter(ocr: bool):
    from docling.datamodel.accelerator_options import AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import (
        PdfPipelineOptions,
        RapidOcrOptions,
        TableFormerMode,
        ThreadedPdfPipelineOptions,
    )
    from docling.document_converter import DocumentConverter, PdfFormatOption
    from docling.pipeline.threaded_standard_pdf_pipeline import ThreadedStandardPdfPipeline

    accelerator = AcceleratorOptions(
        device=settings.docling_device,
        num_threads=settings.docling_num_threads,
    )
    common_options = {
        "accelerator_options": accelerator,
        "do_ocr": ocr,
        "do_table_structure": True,
        "ocr_options": RapidOcrOptions(lang=["chinese"]),
    }
    if settings.docling_device == "cpu":
        pdf_options = PdfPipelineOptions(**common_options)
        pdf_format = PdfFormatOption(pipeline_options=pdf_options)
    else:
        pdf_options = ThreadedPdfPipelineOptions(
            **common_options,
            layout_batch_size=settings.docling_layout_batch_size,
            ocr_batch_size=settings.docling_ocr_batch_size,
            table_batch_size=settings.docling_table_batch_size,
        )
        pdf_format = PdfFormatOption(
            pipeline_cls=ThreadedStandardPdfPipeline,
            pipeline_options=pdf_options,
        )
    pdf_options.table_structure_options.mode = TableFormerMode.ACCURATE
    return DocumentConverter(format_options={InputFormat.PDF: pdf_format})


def _docling_blocks(path: Path, artifact_path: Path) -> list[ParsedBlock]:
    input_path = path
    temporary: Path | None = None
    if not path.name.isascii():
        temporary = artifact_path.parent / f"input-{uuid.uuid4().hex}{path.suffix}"
        temporary.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, temporary)
        input_path = temporary
    converter = _document_converter(_needs_ocr(input_path))
    result = converter.convert(input_path)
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
    if temporary:
        try:
            temporary.unlink(missing_ok=True)
        except PermissionError:
            pass
    return blocks
