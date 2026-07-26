from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup

from .chunking import ParsedBlock, markdown_blocks


def markdown_table(columns: list[str], rows: list[list[str]]) -> str:
    def escape(value: str) -> str:
        return value.replace("|", "\\|").replace("\n", " ")

    header = "| " + " | ".join(escape(value) for value in columns) + " |"
    divider = "|" + "|".join("---" for _ in columns) + "|"
    body = ["| " + " | ".join(escape(value) for value in row) + " |" for row in rows]
    return "\n".join([header, divider, *body])


def _embedded_blocks(html: str) -> list[ParsedBlock]:
    blocks: list[ParsedBlock] = []
    detail_match = re.search(
        r"window\.__detail_data__\s*=\s*(\"(?:\\.|[^\"\\])*\")",
        html,
        flags=re.DOTALL,
    )
    if not detail_match:
        return blocks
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


def html_blocks(html: str) -> list[ParsedBlock]:
    embedded = _embedded_blocks(html)
    soup = BeautifulSoup(html, "html.parser")
    for node in soup(
        [
            "script",
            "style",
            "noscript",
            "nav",
            "header",
            "footer",
            "aside",
            "form",
            "button",
            "svg",
        ]
    ):
        node.decompose()
    section: str | None = soup.title.string.strip() if soup.title and soup.title.string else None
    root = soup.find("article") or soup.find("main") or soup.find(attrs={"role": "main"}) or soup
    blocks: list[ParsedBlock] = []
    for node in root.find_all(["h1", "h2", "h3", "h4", "p", "pre", "table", "li"]):
        if node.name == "p" and node.find_parent(["li", "table"]):
            continue
        if node.name == "li" and node.find_parent("li"):
            continue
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
            table = markdown_table(columns, rows[1:])
            blocks.append(
                ParsedBlock(
                    table,
                    kind="table",
                    section=section,
                    locator=section,
                    metadata={
                        "table_markdown": table,
                        "table_json": {"columns": columns, "data": rows[1:]},
                    },
                )
            )
            continue
        kind = "code" if node.name == "pre" else "text"
        blocks.append(ParsedBlock(text, kind=kind, section=section, locator=section))
    return embedded + blocks
