from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.features.chat.runs.audit import parse_tool_argument_audit
from app.features.chat.runs.models import ConversationRun, ToolExecution
from app.ingestion.chunking import token_count
from app.persistence.models import Message
from app.runtime.workspace.paths import Workspace
from app.runtime.workspace.resources import resource_key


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
    executions = session.execute(
        select(ToolExecution.tool_name, ToolExecution.arguments_json)
        .where(
            ToolExecution.run_id.in_(run_ids),
            ToolExecution.tool_name.in_(_PATH_TOOLS),
            ToolExecution.status == "completed",
        )
        .order_by(ToolExecution.created_at, ToolExecution.id)
    )
    changed = []
    accessed = []
    for tool_name, arguments_json in executions:
        path = parse_tool_argument_audit(arguments_json).arguments.get("path")
        if not isinstance(path, str) or not path.strip():
            continue
        path = path.strip()
        accessed.append(path)
        if tool_name == "edit_file":
            changed.append(path)
    return WorkingSetEvidence(
        changed_paths=_most_recent(changed),
        recent_paths=_most_recent(accessed),
    )


def inherited_resource_versions(
    session: Session,
    run: ConversationRun,
    workspace: Workspace,
) -> dict[str, str]:
    current = session.get(Message, run.user_message_id)
    if current is None or current.seq is None:
        return {}
    executions = session.execute(
        select(ToolExecution.tool_name, ToolExecution.result_json)
        .join(ConversationRun, ConversationRun.id == ToolExecution.run_id)
        .join(Message, Message.id == ConversationRun.user_message_id)
        .where(
            ConversationRun.conversation_id == run.conversation_id,
            ConversationRun.branch_id == run.branch_id,
            ConversationRun.workspace_root == run.workspace_root,
            ConversationRun.reverted_at.is_(None),
            Message.seq < current.seq,
            ToolExecution.tool_name.in_(("read_file", "edit_file")),
            ToolExecution.status == "completed",
        )
        .order_by(Message.seq, ToolExecution.created_at, ToolExecution.id)
    )
    versions: dict[str, str] = {}
    for tool_name, result_json in executions:
        data = json.loads(result_json).get("data") or {}
        files = (
            [(data.get("path"), data.get("content_hash"))]
            if tool_name == "read_file"
            else [
                (item.get("path"), item.get("sha256"))
                for item in data.get("files") or []
            ]
        )
        for raw_path, sha256 in files:
            if not isinstance(raw_path, str) or not isinstance(sha256, str):
                continue
            requested = Path(raw_path)
            if requested.is_absolute():
                continue
            relative = workspace.validate_relative(raw_path)
            versions[resource_key(workspace.root / relative)] = sha256
    return versions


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
