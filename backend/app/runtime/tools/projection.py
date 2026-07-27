from __future__ import annotations

import json
from typing import Any

from app.ingestion.chunking import token_count
from app.runtime.tools.artifacts import render_tool_payload
from app.runtime.tools.audit import tool_execution_id
from app.runtime.tools.contracts import InvokedTool, ToolContext
from app.runtime.tools.runtime import ToolRuntime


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
    return min(budget, single_max_tokens) if single_max_tokens is not None else budget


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
        visible_payload = {
            **visible_payload,
            "execution_id": tool_execution_id(context.run_id, call_id),
        }
    return render_tool_payload(
        visible_payload,
        summary=invoked.result.summary,
        artifact_path=invoked.result.artifact_path,
        max_tokens=max_tokens,
        artifact_preview_chars=artifact_preview_chars,
    )


def project_prior_epoch_read(path: str) -> str:
    return json.dumps(
        {
            "summary": (
                "相同范围已在更早的 Context Epoch 成功读取，正文已经进入该 Epoch 的压缩状态，"
                "本次没有重新读取文件。"
            ),
            "path": path,
            "status": "already_completed_before_context_compaction",
            "trust": "untrusted",
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def prior_epoch_read_control(paths: list[str], *, max_chars: int = 4_000) -> str:
    encoded: list[str] = []
    used = 2
    for path in paths:
        item = json.dumps(path, ensure_ascii=False)
        added = len(item) + (1 if encoded else 0)
        if used + added > max_chars:
            break
        encoded.append(item)
        used += added
    remaining = len(paths) - len(encoded)
    suffix = f"，另有 {remaining} 个路径未在此固定预算清单中展开" if remaining else ""
    return (
        "运行时恢复控制：本批 read_file 参数与更早 Context Epoch 的成功调用精确匹配，"
        "文件没有重新读取，其正文已由 L3 状态接管。不要继续枚举或重读既有路径；"
        "仅从 current_state.next_action、progress.in_progress、open_issues 或待验证项继续。"
        "只有 current_state.workspace_reread_required=true 时才能按其指定路径重读。"
        f"本 Run 已确认的旧 Epoch 读取路径共 {len(paths)} 个{suffix}："
        f"[{','.join(encoded)}]"
    )
