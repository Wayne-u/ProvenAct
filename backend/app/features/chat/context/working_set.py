from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.features.chat.runs.audit import parse_tool_argument_audit
from app.features.chat.runs.models import ToolExecution
from app.ingestion.chunking import token_count


WORKING_SET_TOKEN_BUDGET = 1_000
_PATH_TOOLS = frozenset({"read_file", "edit_file"})


@dataclass(frozen=True)
class WorkingSetEvidence:
    changed_paths: tuple[str, ...] = ()
    recent_paths: tuple[str, ...] = ()


def _most_recent(paths: list[str]) -> tuple[str, ...]:
    ordered: dict[str, None] = {}
    for path in paths:
        if path in ordered:
            del ordered[path]
        ordered[path] = None
    return tuple(reversed(ordered))


def collect_working_set_evidence(
    session: Session,
    run_ids: list[str],
) -> WorkingSetEvidence:
    if not run_ids:
        return WorkingSetEvidence()
    executions = list(
        session.scalars(
            select(ToolExecution)
            .where(
                ToolExecution.run_id.in_(run_ids),
                ToolExecution.tool_name.in_(_PATH_TOOLS),
                ToolExecution.status == "completed",
            )
            .order_by(ToolExecution.created_at, ToolExecution.id)
        )
    )
    changed = []
    accessed = []
    for execution in executions:
        path = parse_tool_argument_audit(execution.arguments_json).arguments.get("path")
        if not isinstance(path, str) or not path.strip():
            continue
        path = path.strip()
        accessed.append(path)
        if execution.tool_name == "edit_file":
            changed.append(path)
    return WorkingSetEvidence(
        changed_paths=_most_recent(changed),
        recent_paths=_most_recent(accessed),
    )


def select_working_set(
    model_paths: list[str],
    evidence: WorkingSetEvidence,
) -> list[str]:
    paths = []
    seen = set()
    for path in model_paths:
        path = path.strip()
        if not path or path in seen:
            continue
        paths.append(path)
        seen.add(path)
    if token_count(json.dumps(paths, ensure_ascii=False)) <= WORKING_SET_TOKEN_BUDGET:
        return paths

    allowed = set(paths)
    candidates = [
        *(path for path in evidence.changed_paths if path in allowed),
        *(path for path in evidence.recent_paths if path in allowed),
        *paths,
    ]
    selected = []
    seen.clear()
    for path in candidates:
        if path in seen:
            continue
        candidate = [*selected, path]
        if token_count(json.dumps(candidate, ensure_ascii=False)) > WORKING_SET_TOKEN_BUDGET:
            continue
        selected.append(path)
        seen.add(path)
    return selected
