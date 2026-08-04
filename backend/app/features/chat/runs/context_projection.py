from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from app.core.config import get_settings
from app.ingestion.chunking import token_count
from app.persistence.database import SessionLocal
from app.runtime.context import serialized_tokens
from app.runtime.tools.state import ToolLoopState

from .models import ToolExecution


@dataclass(frozen=True)
class ToolProjectionResult:
    groups: int = 0
    results: int = 0
    before_tokens: int = 0
    after_tokens: int = 0

    @property
    def changed(self) -> bool:
        return self.results > 0


def _recent_group_start(groups: list[dict[str, Any]], budget: int) -> int:
    used = 0
    start = len(groups)
    for index in range(len(groups) - 1, -1, -1):
        messages = [
            groups[index]["assistant"],
            *groups[index]["results"],
            *(groups[index].get("internal_messages") or []),
        ]
        size = serialized_tokens(messages)
        if used + size > budget:
            break
        start = index
        used += size
    return min(start, max(0, len(groups) - 1))


def _payload(value: str) -> dict[str, Any]:
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _projection(execution: ToolExecution, content: str) -> str:
    visible = _payload(content)
    persisted = _payload(execution.result_json)
    artifact_path = str(persisted.get("artifact_path") or "")
    summary = str(
        visible.get("summary")
        or persisted.get("summary")
        or execution.error
        or f"{execution.tool_name} 已执行"
    )[:1_000]
    return json.dumps(
        {
            "summary": summary,
            "status": execution.status,
            "execution_id": execution.id,
            **({"artifact_path": artifact_path} if artifact_path else {}),
            "continuation": {
                "tool": "read_tool_output",
                "arguments": {
                    "execution_id": execution.id,
                    "offset": 0,
                    "max_chars": get_settings().agent_tool_output_page_chars,
                },
            },
            "context_projection": "artifact" if artifact_path else "execution",
            "truncated": True,
            "trust": "untrusted",
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def compact_old_tool_results(
    run_id: str,
    state: ToolLoopState,
    *,
    recent_tokens: int,
) -> ToolProjectionResult:
    start = _recent_group_start(state.groups, recent_tokens)
    if start <= 0:
        return ToolProjectionResult()
    call_ids = {
        str(result.get("tool_call_id") or "")
        for group in state.groups[:start]
        for result in group["results"]
    }
    with SessionLocal() as session:
        executions = {
            item.call_id: item
            for item in session.scalars(
                select(ToolExecution).where(
                    ToolExecution.run_id == run_id,
                    ToolExecution.call_id.in_(call_ids),
                )
            )
        }
    before = serialized_tokens(
        [
            message
            for group in state.groups[:start]
            for message in (group["assistant"], *group["results"])
        ]
    )
    replacements: list[tuple[dict[str, Any], str]] = []
    for group in state.groups[:start]:
        for result in group["results"]:
            call_id = str(result.get("tool_call_id") or "")
            execution = executions.get(call_id)
            content = str(result.get("content") or "")
            if not execution or _payload(content).get("execution_id") == execution.id:
                continue
            projected = _projection(execution, content)
            if token_count(projected) >= token_count(content):
                continue
            replacements.append((result, projected))
    if not replacements:
        return ToolProjectionResult()
    for result, projected in replacements:
        result["content"] = projected
    after = serialized_tokens(
        [
            message
            for group in state.groups[:start]
            for message in (group["assistant"], *group["results"])
        ]
    )
    state.lineage_message_count = 0
    state.lineage_prefix_hash = ""
    state.lineage_input_tokens = 0
    return ToolProjectionResult(start, len(replacements), before, after)


def compact_retry_dialogue(dialogue: list[dict[str, Any]]) -> list[dict[str, Any]]:
    projected: list[dict[str, Any]] = []
    for message in dialogue:
        copy = dict(message)
        calls = []
        for call in message.get("tool_calls") or []:
            item = dict(call)
            function = dict(item.get("function") or {})
            arguments = str(function.get("arguments") or "")
            if arguments:
                function["arguments"] = json.dumps(
                    {
                        "context_projection": "arguments_omitted",
                        "sha256": hashlib.sha256(arguments.encode("utf-8")).hexdigest(),
                    },
                    separators=(",", ":"),
                )
            item["function"] = function
            calls.append(item)
        if calls:
            copy["tool_calls"] = calls
        projected.append(copy)
    return projected


def is_context_length_error(error: Exception) -> bool:
    status = getattr(error, "status_code", None)
    body = getattr(error, "body", None)
    detail = json.dumps(body, ensure_ascii=False) if body is not None else str(error)
    normalized = detail.casefold()
    return status in {400, 413} and any(
        marker in normalized
        for marker in (
            "context_length_exceeded",
            "maximum context length",
            "prompt is too long",
            "input is too long",
        )
    )
