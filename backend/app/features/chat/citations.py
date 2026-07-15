from __future__ import annotations

import re
from typing import Any


def used_citations(
    answer: str, citations: list[dict[str, Any]]
) -> tuple[str, list[dict[str, Any]]]:
    by_id = {item.get("evidence_id"): item for item in citations if item.get("evidence_id")}
    order: list[str] = []
    for match in re.finditer(r"\[E(\d+)\]", answer):
        evidence_id = f"E{match.group(1)}"
        if evidence_id in by_id and evidence_id not in order:
            order.append(evidence_id)
    indexes = {evidence_id: index for index, evidence_id in enumerate(order, 1)}

    def replace(match: re.Match[str]) -> str:
        evidence_id = f"E{match.group(1)}"
        return f"[{indexes[evidence_id]}]" if evidence_id in indexes else ""

    rendered = re.sub(r"\[E(\d+)\]", replace, answer)
    selected = []
    for evidence_id in order:
        citation = dict(by_id[evidence_id])
        citation["index"] = indexes[evidence_id]
        selected.append(citation)
    return rendered.strip(), selected
