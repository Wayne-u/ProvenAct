from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .tool_contracts import ToolContext, ToolInputError, ToolSpec
from .tool_memo import RunToolMemo
from .tool_runtime import PreparedToolCall, ToolRuntime


@dataclass(frozen=True)
class ToolCallPlan:
    raw: dict[str, Any]
    call_id: str
    name: str
    arguments: dict[str, Any]
    error: str
    prepared: PreparedToolCall | None
    cache_key: str | None
    cached: bool

    @property
    def spec(self) -> ToolSpec | None:
        return self.prepared.spec if self.prepared else None


def plan_tool_call(
    call: dict[str, Any],
    runtime: ToolRuntime,
    context: ToolContext,
    memo: RunToolMemo,
) -> ToolCallPlan:
    call_id = str(call.get("id") or "")
    function = call.get("function") or {}
    name = str(function.get("name") or "")
    if not call_id or not name:
        raise RuntimeError("模型返回了不完整的工具调用")
    error = ""
    try:
        arguments = json.loads(function.get("arguments") or "{}")
        if not isinstance(arguments, dict):
            arguments = {}
            error = "工具参数必须是 JSON 对象"
    except (json.JSONDecodeError, TypeError):
        arguments = {}
        error = "工具参数不是有效 JSON"
    prepared = None
    if not error:
        try:
            prepared = runtime.prepare(name, arguments)
        except ToolInputError as exc:
            error = str(exc)
    cache_key = memo.key(context, prepared.spec, prepared.parameters) if prepared else None
    if prepared:
        arguments = prepared.arguments
    return ToolCallPlan(
        call,
        call_id,
        name,
        arguments,
        error,
        prepared,
        cache_key,
        memo.contains(cache_key),
    )


def assistant_tool_message(
    decision: dict[str, Any], plans: list[ToolCallPlan]
) -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant",
        "content": decision.get("content") or "",
        "tool_calls": [plan.raw for plan in plans],
    }
    if decision.get("reasoning_content"):
        message["reasoning_content"] = decision["reasoning_content"]
    return message
