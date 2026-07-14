from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from functools import lru_cache
from pathlib import Path

from bs4 import BeautifulSoup

from ..core.config import get_settings
from .chunking import CODE_EXTENSIONS, ParsedBlock, code_blocks, markdown_blocks

TEXT_EXTENSIONS = {".txt", ".csv"}
MARKUP_EXTENSIONS = {".md", ".markdown"}
HTML_EXTENSIONS = {".html", ".htm"}

# DocumentConverter / Docling 支持的常见 Office 与图片格式
OFFICE_EXTENSIONS = {
    ".docx", ".doc", ".xlsx", ".pptx",
    ".odt", ".ods", ".odp", ".rtf", ".epub",
}
IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tiff", ".tif", ".webp",
}

SUPPORTED_EXTENSIONS = (
    CODE_EXTENSIONS
    | TEXT_EXTENSIONS
    | MARKUP_EXTENSIONS
    | HTML_EXTENSIONS
    | OFFICE_EXTENSIONS
    | IMAGE_EXTENSIONS
    | {".pdf"}
)


def is_supported_document(path: Path) -> bool:
    """判断文件是否属于可解析的资料格式。"""
    if path.name.startswith("~$"):
        return False
    suffix = path.suffix.lower()
    if not suffix:
        return False
    # Dockerfile / Makefile 等无点后缀但常以特定文件名出现
    if path.name.lower() in {"dockerfile", "makefile", "gnumakefile"}:
        return True
    return suffix in SUPPORTED_EXTENSIONS


settings = get_settings()


def _read_text(path: Path) -> str:
    content = path.read_bytes()
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return content.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise ValueError("文本编码不受支持，请转换为 UTF-8 或 GB18030") from exc


def parse_document(path: Path, artifact_path: Path) -> list[ParsedBlock]:
    suffix = path.suffix.lower()
    if suffix in CODE_EXTENSIONS:
        return code_blocks(path, _read_text(path))
    if suffix in MARKUP_EXTENSIONS:
        return markdown_blocks(_read_text(path))
    if suffix in TEXT_EXTENSIONS:
        text = _read_text(path)
        return [ParsedBlock(text, section=path.name, locator=path.name)]
    if suffix in HTML_EXTENSIONS:
        return _html_blocks(_read_text(path))
    if suffix in IMAGE_EXTENSIONS:
        return _image_blocks(path)
    if suffix == ".pdf":
        return _pdf_ocr_blocks(path) if _needs_ocr(path) else _pdf_text_blocks(path)
    return _docling_blocks(path, artifact_path)


def parse_document_isolated(path: Path, artifact_path: Path) -> list[ParsedBlock]:
    suffix = path.suffix.lower()
    if suffix in CODE_EXTENSIONS | TEXT_EXTENSIONS | MARKUP_EXTENSIONS | HTML_EXTENSIONS:
        return parse_document(path, artifact_path)
    if suffix == ".pdf" and not _needs_ocr(path):
        return _pdf_text_blocks(path)
    output = artifact_path.with_suffix(".blocks.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    log_path = settings.log_dir / "parsing.log"
    with log_path.open("a", encoding="utf-8") as log:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "app.ingestion.parsing_worker",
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
        if node.name == "table":
            rows = [
                [cell.get_text(" ", strip=True) for cell in row.find_all(["th", "td"])]
                for row in node.find_all("tr")
            ]
            rows = [row for row in rows if row]
            if not rows:
                continue
            width = max(len(row) for row in rows)
            rows = [row + [""] * (width - len(row)) for row in rows]
            columns = [value or f"列{index + 1}" for index, value in enumerate(rows[0])]
            markdown = _markdown_table(columns, rows[1:])
            blocks.append(
                ParsedBlock(
                    markdown,
                    kind="table",
                    section=section,
                    locator=section,
                    metadata={
                        "table_markdown": markdown,
                        "table_json": {"columns": columns, "data": rows[1:]},
                    },
                )
            )
            continue
        kind = "code" if node.name == "pre" else "text"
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


@lru_cache
def _ocr_reader():
    from rapidocr import RapidOCR

    return RapidOCR()


def _ocr_text(image) -> str:
    result = _ocr_reader()(image)
    return "\n".join(result.txts or ()).strip()


def _image_blocks(path: Path) -> list[ParsedBlock]:
    text = _ocr_text(path)
    if not text:
        raise ValueError(f"图片未识别出文字: {path.name}")
    return [ParsedBlock(text, section=path.name, locator=path.name, metadata={"parser": "ocr"})]


def _pdf_ocr_blocks(path: Path) -> list[ParsedBlock]:
    import pypdfium2

    document = pypdfium2.PdfDocument(path)
    blocks: list[ParsedBlock] = []
    for index in range(len(document)):
        bitmap = document[index].render(scale=2)
        text = _ocr_text(bitmap.to_numpy())
        if text:
            page = index + 1
            blocks.append(
                ParsedBlock(
                    text,
                    section=path.stem,
                    page=page,
                    locator=f"page:{page}",
                    metadata={"parser": "ocr"},
                )
            )
    if not blocks:
        raise ValueError(f"PDF 未识别出文字: {path.name}")
    return blocks


def _pdf_text_blocks(path: Path) -> list[ParsedBlock]:
    import pypdfium2

    document = pypdfium2.PdfDocument(path)
    blocks: list[ParsedBlock] = []
    current_section = path.stem
    for index in range(len(document)):
        text = document[index].get_textpage().get_text_range().strip()
        if not text:
            continue
        page = index + 1
        buffer: list[str] = []

        def flush() -> None:
            value = "\n".join(buffer).strip()
            if value:
                blocks.append(
                    ParsedBlock(
                        text=value,
                        section=current_section,
                        page=page,
                        locator=f"page:{page}",
                        metadata={"parser": "pdf_text", "heading_path": current_section},
                    )
                )
            buffer.clear()

        raw_lines = text.splitlines()
        cursor = 0
        while cursor < len(raw_lines):
            table_rows: list[list[str]] = []
            table_end = cursor
            while table_end < len(raw_lines):
                cells = _pdf_table_cells(raw_lines[table_end])
                if not cells:
                    break
                table_rows.append(cells)
                table_end += 1
            if len(table_rows) >= 3:
                flush()
                width = max(len(row) for row in table_rows)
                rows = [row + [""] * (width - len(row)) for row in table_rows]
                columns = [value or f"列{index + 1}" for index, value in enumerate(rows[0])]
                markdown = _markdown_table(columns, rows[1:])
                blocks.append(
                    ParsedBlock(
                        text=markdown,
                        kind="table",
                        section=current_section,
                        page=page,
                        locator=f"page:{page}:table",
                        metadata={
                            "parser": "pdf_text",
                            "heading_path": current_section,
                            "table_markdown": markdown,
                            "table_json": {"columns": columns, "data": rows[1:]},
                        },
                    )
                )
                cursor = table_end
                continue
            raw_line = raw_lines[cursor]
            cursor += 1
            line = re.sub(r"\s+", " ", raw_line).strip()
            if not line:
                if buffer and buffer[-1] != "":
                    buffer.append("")
                continue
            if _looks_like_pdf_heading(line):
                flush()
                current_section = line
                continue
            buffer.append(line)
        flush()
    if not blocks:
        raise ValueError(f"PDF 没有可提取文本: {path.name}")
    return blocks


def _pdf_table_cells(line: str) -> list[str] | None:
    cells = [item.strip() for item in re.split(r"\t+| {2,}", line.strip()) if item.strip()]
    return cells if len(cells) >= 2 else None


def _markdown_table(columns: list[str], rows: list[list[str]]) -> str:
    def escape(value: str) -> str:
        return value.replace("|", "\\|").replace("\n", " ")

    header = "| " + " | ".join(escape(value) for value in columns) + " |"
    divider = "|" + "|".join("---" for _ in columns) + "|"
    body = ["| " + " | ".join(escape(value) for value in row) + " |" for row in rows]
    return "\n".join([header, divider, *body])


def _looks_like_pdf_heading(line: str) -> bool:
    if len(line) > 100:
        return False
    normalized = line.strip(" #*\t")
    if re.search(r"\.{4,}|…{2,}", normalized):
        return False
    if normalized in {
        "摘要",
        "关键词",
        "引言",
        "绪论",
        "结论",
        "总结",
        "参考文献",
        "致谢",
        "附录",
        "Abstract",
        "Introduction",
        "Conclusion",
        "References",
    }:
        return True
    return bool(
        re.match(r"^第[一二三四五六七八九十百0-9]+[章节篇]\s*\S+", normalized)
        or re.match(r"^(?:\d+\.){0,3}\d+\s+[\u4e00-\u9fffA-Za-z]\S*", normalized)
        or re.match(r"^[一二三四五六七八九十]+、\s*\S+", normalized)
    )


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
        "layout_batch_size": settings.docling_layout_batch_size,
        "ocr_batch_size": settings.docling_ocr_batch_size,
        "table_batch_size": settings.docling_table_batch_size,
        "queue_max_size": 4,
    }
    if settings.docling_device == "cpu":
        pdf_options = PdfPipelineOptions(**common_options)
        pdf_format = PdfFormatOption(pipeline_options=pdf_options)
    else:
        pdf_options = ThreadedPdfPipelineOptions(
            **common_options,
        )
        pdf_format = PdfFormatOption(
            pipeline_cls=ThreadedStandardPdfPipeline,
            pipeline_options=pdf_options,
        )
    pdf_options.table_structure_options.mode = TableFormerMode.ACCURATE
    return DocumentConverter(format_options={InputFormat.PDF: pdf_format})


def _convert_legacy_doc(path: Path, output_dir: Path) -> Path:
    if os.name != "nt":
        raise RuntimeError("旧版 .doc 导入需要 Windows Microsoft Word")
    try:
        import pythoncom
        import win32com.client
    except ImportError as exc:
        raise RuntimeError("旧版 .doc 导入缺少 pywin32") from exc

    output_dir.mkdir(parents=True, exist_ok=True)
    output = (output_dir / f"converted-{uuid.uuid4().hex}.docx").resolve()
    document = None
    word = None
    pythoncom.CoInitialize()
    try:
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        word.AutomationSecurity = 3
        document = word.Documents.Open(
            FileName=str(path.resolve()),
            ConfirmConversions=False,
            ReadOnly=True,
            AddToRecentFiles=False,
        )
        document.SaveAs2(str(output), FileFormat=16)
    except Exception as exc:
        output.unlink(missing_ok=True)
        raise RuntimeError(f"旧版 .doc 转换失败: {path.name}") from exc
    finally:
        try:
            if document is not None:
                document.Close(False)
        finally:
            try:
                if word is not None:
                    word.Quit()
            finally:
                pythoncom.CoUninitialize()
    return output


def _docling_blocks(path: Path, artifact_path: Path) -> list[ParsedBlock]:
    input_path = path
    temporary: Path | None = None
    if path.suffix.lower() == ".doc":
        temporary = _convert_legacy_doc(path, artifact_path.parent)
        input_path = temporary
    elif not path.name.isascii():
        temporary = artifact_path.parent / f"input-{uuid.uuid4().hex}{path.suffix}"
        temporary.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, temporary)
        input_path = temporary
    needs_ocr = input_path.suffix.lower() == ".pdf" and _needs_ocr(input_path)
    converter = _document_converter(needs_ocr)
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
        if "table" in label and hasattr(item, "export_to_dataframe"):
            dataframe = item.export_to_dataframe(doc=document)
            metadata["table_json"] = dataframe.to_dict(orient="split")
            metadata["table_markdown"] = text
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
