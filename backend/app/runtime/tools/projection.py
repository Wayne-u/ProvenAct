from __future__ import annotations

import json
from typing import Any

from app.core.config import get_settings
from app.ingestion.chunking import token_count
from app.runtime.tools.artifacts import render_tool_payload
from app.runtime.tools.audit import tool_execution_id
from app.runtime.tools.contracts import InvokedTool, ToolContext
from app.runtime.tools.runtime import ToolRuntime


MIN_TOOL_RESULT_TOKENS = 32


def result_token_budget(
    *,
    active_tool_tokens: int,
    assistant_message: dict[str, Any],
    pending_messages: list[dict[str, Any]],
    active_max_tokens: int,
    batch_max_tokens: int | None,
    single_max_tokens: int | None,
    remaining_slots: int,
) -> int:
    assistant_tokens = token_count(
        json.dumps(assistant_message, ensure_ascii=False, separators=(",", ":"))
    )
    pending_tokens = sum(
        token_count(str(message.get("content") or "")) for message in pending_messages
    )
    active_remaining = max(
        0,
        active_max_tokens - active_tool_tokens - assistant_tokens - pending_tokens,
    )
    batch_remaining = (
        active_remaining
        if batch_max_tokens is None
        else max(0, batch_max_tokens - pending_tokens)
    )
    budget = min(active_remaining, batch_remaining) // max(1, remaining_slots)
    upper = min(
        active_max_tokens,
        batch_remaining,
        single_max_tokens if single_max_tokens is not None else active_max_tokens,
    )
    return min(upper, max(MIN_TOOL_RESULT_TOKENS, budget))


def project_tool_result(
    runtime: ToolRuntime,
    context: ToolContext,
    invoked: InvokedTool,
    *,
    call_id: str,
    max_tokens: int,
    artifact_preview_chars: int | None,
) -> str:
    visible_payload = invoked.result.visible_payload()
    full_content = json.dumps(
        {
            "summary": invoked.result.summary,
            **visible_payload,
            "trust": "untrusted",
        },
        ensure_ascii=False,
        default=str,
        separators=(",", ":"),
    )
    if token_count(full_content) > max_tokens:
        runtime.persist_result_artifact(
            context,
            call_id,
            invoked,
            threshold_tokens=0,
        )
    if invoked.result.artifact_path:
        execution_id = tool_execution_id(context.run_id, call_id)
        visible_payload = {
            **visible_payload,
            "execution_id": execution_id,
        }
        media_type = invoked.result.artifact_media_type.partition(";")[0].strip().lower()
        if (
            not media_type
            or media_type.startswith("text/")
            or media_type == "application/json"
            or media_type.endswith("+json")
        ):
            visible_payload["continuation"] = {
                "tool": "read_tool_output",
                "arguments": {
                    "execution_id": execution_id,
                    "offset": 0,
                    "max_chars": get_settings().agent_tool_output_page_chars,
                },
            }
    return render_tool_payload(
        visible_payload,
        summary=invoked.result.summary,
        artifact_path=invoked.result.artifact_path,
        max_tokens=max_tokens,
        artifact_preview_chars=artifact_preview_chars,
    )
