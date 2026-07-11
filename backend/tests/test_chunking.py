from pathlib import Path

from app.chunking import ParsedBlock, chunk_blocks, code_blocks, markdown_blocks, token_count


def test_markdown_preserves_sections():
    blocks = markdown_blocks("# 简介\n第一段\n\n## 安装\n第二段")
    assert [block.section for block in blocks] == ["简介", "安装"]


def test_python_code_uses_symbol_boundaries():
    blocks = code_blocks(Path("sample.py"), "def first():\n    return 1\n\nclass Second:\n    pass")
    assert [block.section for block in blocks] == ["first", "Second"]
    assert all(block.kind == "code" for block in blocks)


def test_large_text_is_split_with_target_size():
    chunks = chunk_blocks([ParsedBlock("内容 " * 1200, section="长文")], target=128, overlap=16)
    assert len(chunks) > 2
    assert max(token_count(chunk.text) for chunk in chunks) <= 128

