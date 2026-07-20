from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.runtime.internal_protocol import contains_internal_tool_protocol
from app.runtime.tools.state import ToolLoopOutcome
from app.features.chat.runs.models import ToolExecution


def _json_object(value: str) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _json_list(value: str) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(value or "[]")
    except json.JSONDecodeError:
        return []
    return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []


def _safe_text(value: object, limit: int = 2_000) -> str:
    text = str(value or "").strip()
    if contains_internal_tool_protocol(text):
        return "已省略包含内部工具协议的内容"
    return text[:limit]


def _parameters(execution: ToolExecution) -> list[dict[str, object]]:
    fields = []
    for item in _json_list(execution.arguments_json)[:20]:
        label = _safe_text(item.get("label"), 100)
        value = item.get("value")
        if isinstance(value, list):
            safe_value: str | list[str] = [_safe_text(part, 500) for part in value[:30]]
        else:
            safe_value = _safe_text(value, 2_000)
        fields.append({"label": label, "value": safe_value})
    return fields


def _file_changes(result: dict[str, Any]) -> list[dict[str, object]]:
    data = result.get("data")
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, list):
        return []
    changes = []
    for item in files[:100]:
        if not isinstance(item, dict):
            continue
        changes.append(
            {
                "path": _safe_text(item.get("path"), 1_000),
                "operation": _safe_text(item.get("operation"), 40),
                "additions": int(item.get("additions") or 0),
                "deletions": int(item.get("deletions") or 0),
                "sha256": _safe_text(item.get("sha256"), 64),
            }
        )
    return changes


def _shell_result(execution: ToolExecution, result: dict[str, Any]) -> dict[str, object] | None:
    if execution.tool_name != "shell":
        return None
    data = result.get("data")
    data = data if isinstance(data, dict) else {}
    parameters = _parameters(execution)
    parameter_map = {
        str(item["label"]): item["value"]
        for item in parameters
        if isinstance(item.get("value"), str)
    }
    artifact = str(result.get("artifact_path") or data.get("artifact_path") or "")
    return {
        "command": parameter_map.get("命令", ""),
        "cwd": parameter_map.get("工作目录", "."),
        "exit_code": data.get("exit_code"),
        "elapsed_ms": int(data.get("elapsed_ms") or execution.elapsed_ms),
        "timed_out": bool(data.get("timed_out")),
        "truncated": bool(data.get("truncated")),
        "artifact": PurePosixPath(artifact).name if artifact else "",
    }


def _evidence(citations: list[dict[str, Any]]) -> list[dict[str, object]]:
    projected = []
    seen: set[str] = set()
    for item in citations:
        evidence_id = _safe_text(item.get("evidence_id"), 50)
        key = evidence_id or json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
        if key in seen:
            continue
        seen.add(key)
        projected.append(
            {
                "evidence_id": evidence_id,
                "source_type": _safe_text(item.get("source_type"), 50),
                "title": _safe_text(item.get("document_name") or item.get("path"), 500),
                "location": _safe_text(
                    item.get("section") or item.get("line_range") or item.get("page"),
                    300,
                ),
                "excerpt": _safe_text(item.get("excerpt") or item.get("text"), 1_500),
            }
        )
        if len(projected) >= 40:
            break
    return projected


def build_execution_ledger(
    session: Session,
    run_id: str,
    user_goal: str,
    outcome: ToolLoopOutcome,
) -> dict[str, object]:
    executions = list(
        session.scalars(
            select(ToolExecution)
            .where(ToolExecution.run_id == run_id)
            .order_by(ToolExecution.created_at, ToolExecution.id)
        )
    )
    actions: list[dict[str, object]] = []
    file_changes: list[dict[str, object]] = []
    shell_executions: list[dict[str, object]] = []
    failed_actions: list[dict[str, str]] = []
    artifacts: list[dict[str, str]] = []
    for execution in executions:
        result = _json_object(execution.result_json)
        action = {
            "tool": execution.tool_name,
            "status": execution.status,
            "summary": _safe_text(result.get("summary") or execution.error),
            "parameters": _parameters(execution),
        }
        actions.append(action)
        file_changes.extend(_file_changes(result))
        shell = _shell_result(execution, result)
        if shell:
            shell_executions.append(shell)
        if execution.status in {"error", "canceled"}:
            failed_actions.append(
                {
                    "tool": execution.tool_name,
                    "reason": _safe_text(execution.error or result.get("summary")),
                }
            )
        artifact = str(result.get("artifact_path") or "")
        if artifact:
            artifacts.append(
                {"tool": execution.tool_name, "artifact": PurePosixPath(artifact).name}
            )
    unfinished = [f"运行因 {outcome.stop_reason} 停止，用户目标尚未确认完成"]
    unfinished.extend(
        f"{item['tool']}：{item['reason']}" for item in failed_actions[:20]
    )
    return {
        "version": 1,
        "user_goal": _safe_text(user_goal, 12_000),
        "stop": {
            "reason": outcome.stop_reason,
            "detail": _safe_text(outcome.stop_detail),
        },
        "actions": actions,
        "file_changes": file_changes,
        "shell_executions": shell_executions,
        "failed_actions": failed_actions,
        "artifacts": artifacts,
        "evidence": _evidence(outcome.citations),
        "unfinished_items": unfinished,
    }
