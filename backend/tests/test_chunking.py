from pathlib import Path

from app.ingestion.chunking import (
    CODE_EXTENSIONS,
    ParsedBlock,
    build_chunk_tree,
    code_blocks,
    markdown_blocks,
    token_count,
)
from app.ingestion.parsing import (
    _image_blocks,
    _looks_like_pdf_heading,
    _markdown_table,
    _pdf_table_cells,
    is_supported_document,
    parse_document,
)


def test_markdown_preserves_sections():
    blocks = markdown_blocks("# 简介\n第一段\n\n## 安装\n第二段")
    assert [block.section for block in blocks] == ["简介", "简介 / 安装"]


def test_markdown_table_becomes_structured_table_block():
    blocks = markdown_blocks("# 校准结果\n| 方案 | 误差 |\n|---|---|\n| TCXO | 0.5 ppm |")
    assert blocks[0].kind == "table"
    assert blocks[0].metadata["table_json"]["columns"] == ["方案", "误差"]
    assert blocks[0].metadata["table_json"]["data"] == [["TCXO", "0.5 ppm"]]


def test_python_code_uses_symbol_boundaries():
    blocks = code_blocks(Path("sample.py"), "def first():\n    return 1\n\nclass Second:\n    pass")
    assert [block.section for block in blocks] == ["sample.py / module", "sample.py / Second"]
    assert all(block.kind == "code" for block in blocks)


def test_python_class_is_parent_and_methods_are_children():
    source = "class Clock:\n    scale = 1\n\n    def calibrate(self):\n        return 1\n\n    def compensate(self):\n        return 2\n"
    tree = build_chunk_tree("code-doc", "clock.py", code_blocks(Path("clock.py"), source))
    class_parent = next(item for item in tree.parents if item.heading_path == "clock.py / Clock")
    symbols = {
        child.metadata.get("symbol")
        for child in tree.children
        if child.parent_id == class_parent.id
    }
    assert symbols == {"Clock", "calibrate", "compensate"}


def test_table_children_repeat_headers_without_character_truncation():
    table = "| 名称 | 数值 |\n|---|---|\n" + "\n".join(
        f"| 晶振-{index} | {index} ppm |" for index in range(180)
    )
    tree = build_chunk_tree("table-doc", "calibration.md", [ParsedBlock(table, kind="table")])
    assert len(tree.children) > 1
    assert all(child.text.startswith("| 名称 | 数值 |\n|---|---|") for child in tree.children)


def test_table_structure_metadata_is_preserved_on_parent_and_children():
    metadata = {"table_json": {"columns": ["名称", "数值"], "data": [["晶振", "5 ppm"]]}}
    tree = build_chunk_tree(
        "table-json",
        "calibration.pdf",
        [
            ParsedBlock(
                "| 名称 | 数值 |\n|---|---|\n| 晶振 | 5 ppm |", kind="table", metadata=metadata
            )
        ],
    )
    assert tree.parents[0].metadata["table_json"] == metadata["table_json"]
    assert tree.children[0].metadata["table_json"] == metadata["table_json"]


def test_pdf_heading_detection_supports_chinese_and_numbered_sections():
    assert _looks_like_pdf_heading("第三章 晶振误差模型")
    assert _looks_like_pdf_heading("2.1 Temperature compensation")
    assert _looks_like_pdf_heading("结论")
    assert not _looks_like_pdf_heading("2.1 晶振模型.......................... 12")
    assert not _looks_like_pdf_heading("该方法在实验中将平均误差降低到 5 ppm。")


def test_dense_pdf_table_rows_become_markdown_without_losing_columns():
    assert _pdf_table_cells("方案    误差(ppm)    功耗") == ["方案", "误差(ppm)", "功耗"]
    markdown = _markdown_table(["方案", "误差"], [["TCXO", "0.5"], ["OCXO", "0.1"]])
    assert markdown.count("| TCXO | 0.5 |") == 1
    assert markdown.startswith("| 方案 | 误差 |")


def test_large_text_is_split_with_target_size():
    tree = build_chunk_tree("doc", "长文.md", [ParsedBlock("内容 " * 1200, section="长文")])
    assert len(tree.children) > 2
    assert max(token_count(chunk.text) for chunk in tree.children) <= 350


def test_c_file_is_treated_as_single_code_block(tmp_path: Path) -> None:
    source = tmp_path / "sample.c"
    source.write_text("#include <stdio.h>\n\nint main(void) {\n    return 0;\n}\n", encoding="utf-8")
    artifact = tmp_path / "artifact.json"
    blocks = parse_document(source, artifact)
    assert len(blocks) == 1
    assert blocks[0].kind == "code"
    assert "main" in blocks[0].text


def test_header_file_is_treated_as_code(tmp_path: Path) -> None:
    source = tmp_path / "led_control.h"
    source.write_text("#ifndef LED_CONTROL_H\n#define LED_CONTROL_H\nvoid led_init(void);\n#endif\n", encoding="utf-8")
    artifact = tmp_path / "artifact.json"
    blocks = parse_document(source, artifact)
    assert all(block.kind == "code" for block in blocks)
    assert any("led_init" in block.text for block in blocks)


def test_gb18030_header_file_is_decoded(tmp_path: Path) -> None:
    source = tmp_path / "bool.h"
    source.write_bytes("// 中文注释\nbool enabled;\n".encode("gb18030"))
    blocks = parse_document(source, tmp_path / "artifact.json")
    assert "中文注释" in blocks[0].text


def test_common_code_extensions_are_recognized() -> None:
    assert {".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift", ".kt", ".sh", ".json", ".yaml"}.issubset(CODE_EXTENSIONS)


def test_office_lock_files_are_rejected_and_legacy_word_is_accepted() -> None:
    assert not is_supported_document(Path("~$报告.docx"))
    assert is_supported_document(Path("旧版报告.doc"))


def test_extensionless_build_files_are_supported_and_parsed_as_code(
    tmp_path: Path,
) -> None:
    for name in ("Dockerfile", "Makefile", "GNUmakefile"):
        source = tmp_path / name
        source.write_text("target:\n\t@echo ready\n", encoding="utf-8")

        assert is_supported_document(source)
        blocks = parse_document(source, tmp_path / f"{name}.artifact.json")
        assert blocks[0].kind == "code"
        assert "echo ready" in blocks[0].text


def test_image_uses_direct_ocr(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "scan.png"
    source.write_bytes(b"image")
    monkeypatch.setattr("app.ingestion.parsing._ocr_text", lambda _image: "识别出的正文")
    blocks = _image_blocks(source)
    assert blocks[0].text == "识别出的正文"
    assert blocks[0].metadata["parser"] == "ocr"
