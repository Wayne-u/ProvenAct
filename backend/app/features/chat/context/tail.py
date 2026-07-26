from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from app.runtime.context import serialized_tokens
from app.runtime.tools.artifacts import render_tool_receipt
from app.runtime.tools.context import ToolContextExhausted

from .memory import ContextTail, TailGroup


@dataclass(frozen=True)
class ExecutionRef:
    id: str
    has_artifact: bool


@dataclass(frozen=True)
class ToolCompactionResult:
    tail: ContextTail
    before_tokens: int
    after_tokens: int
    compacted_groups: int
    protected_groups: int
    reason: Literal["none", "high_water", "hard_limit"]

    @property
    def changed(self) -> bool:
        return self.compacted_groups > 0


def _tool_names(assistant: dict[str, Any]) -> list[str]:
    return [
        str((call.get("function") or {}).get("name") or "")
        for call in assistant.get("tool_calls") or []
    ]


def tail_from_state(
    groups: list[dict[str, Any]],
    execution_refs: dict[str, ExecutionRef],
) -> ContextTail:
    tail_groups: list[TailGroup] = []
    previous_seq = 0
    for source in groups:
        assistant = dict(source["assistant"])
        results = [dict(item) for item in source["results"]]
        internal_messages = [
            dict(item) for item in source.get("internal_messages") or []
        ]
        seq = int(source.get("seq") or previous_seq + 1)
        previous_seq = seq
        call_ids = [str(call.get("id") or "") for call in assistant.get("tool_calls") or []]
        execution_ids = [
            str(value)
            for value in source.get("execution_ids") or []
            if isinstance(value, str) and value
        ] or [
            execution_refs[call_id].id
            for call_id in call_ids
            if call_id in execution_refs
        ]
        artifact_execution_ids = [
            str(value)
            for value in source.get("artifact_execution_ids") or []
            if isinstance(value, str) and value
        ] or [
            execution_refs[call_id].id
            for call_id in call_ids
            if call_id in execution_refs and execution_refs[call_id].has_artifact
        ]
        tool_names = _tool_names(assistant) or [
            str(value)
            for value in source.get("tool_names") or []
            if isinstance(value, str) and value
        ]
        tail_groups.append(
            TailGroup(
                seq=seq,
                state=str(source.get("state") or "raw"),
                assistant=assistant,
                results=results,
                internal_messages=internal_messages,
                context_keys=sorted(set(source.get("context_keys") or [])),
                kind=source["kind"],
                tool_names=tool_names,
                token_count=serialized_tokens(
                    [assistant, *results, *internal_messages]
                ),
                execution_ids=execution_ids,
                artifact_execution_ids=artifact_execution_ids,
            )
        )
    return ContextTail(groups=tail_groups)


def apply_tail_to_state(tail: ContextTail, groups: list[dict[str, Any]]) -> None:
    groups[:] = [group.model_dump(mode="json") for group in tail.groups]


def tail_token_count(tail: ContextTail) -> int:
    return serialized_tokens(
        [
            message
            for group in tail.groups
            for message in (
                group.assistant,
                *group.results,
                *group.internal_messages,
            )
        ]
    )


def _payload(result: dict[str, Any]) -> dict[str, Any]:
    content = result.get("content")
    if not isinstance(content, str):
        return {}
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _receipt_records(group: TailGroup) -> list[dict[str, Any]]:
    content = group.assistant.get("content")
    if not isinstance(content, str):
        return []
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, dict) or payload.get("context_record") != "historical_tool_receipts":
        return []
    return [item for item in payload.get("calls") or [] if isinstance(item, dict)]


def group_failed(group: TailGroup) -> bool:
    payloads = [_payload(result) for result in group.results]
    payloads.extend(
        record["result"]
        for record in _receipt_records(group)
        if isinstance(record.get("result"), dict)
    )
    for payload in payloads:
        if payload.get("status") in {"failed", "denied"}:
            return True
        if payload.get("is_error") is True:
            return True
        exit_code = payload.get("exit_code")
        if isinstance(exit_code, int) and exit_code != 0:
            return True
    return False


def _call_arguments(call: dict[str, Any]) -> dict[str, Any]:
    function = call.get("function") or {}
    try:
        arguments = json.loads(str(function.get("arguments") or "{}"))
    except json.JSONDecodeError:
        return {}
    return arguments if isinstance(arguments, dict) else {}


def _call_receipt(
    call: dict[str, Any],
    result: dict[str, Any],
    execution_id: str,
    artifact_execution_id: str,
) -> dict[str, Any]:
    function = call.get("function") or {}
    arguments = _call_arguments(call)
    payload = _payload(result)
    record: dict[str, Any] = {
        "tool": str(function.get("name") or ""),
        "result": json.loads(
            render_tool_receipt(
                str(result.get("content") or ""),
                execution_id=artifact_execution_id,
            )
        ),
    }
    if execution_id:
        record["execution_id"] = execution_id
    for key in ("operation", "path", "cwd", "url"):
        value = arguments.get(key)
        if isinstance(value, str) and value:
            record[key] = value
    for key in ("command", "query"):
        value = arguments.get(key)
        if isinstance(value, str) and value:
            record[f"{key}_excerpt"] = value[:500]
            if len(value) > 500:
                record[f"{key}_chars"] = len(value)
    for key in (
        "start_line",
        "end_line",
        "sha256",
        "dependency_hash",
        "exit_code",
        "additions",
        "deletions",
        "truncated",
        "provider",
        "requested_url",
        "final_url",
        "title",
        "mime_type",
        "content_hash",
        "result_count",
    ):
        value = payload.get(key)
        if isinstance(value, (str, int, bool)):
            record["result"][key] = value
    web_results = payload.get("results")
    if record["tool"] == "web_search" and isinstance(web_results, list):
        record["result"]["results"] = [
            {
                key: item[key]
                for key in ("title", "url", "domain", "published_at")
                if item.get(key) is not None
            }
            for item in web_results[:8]
            if isinstance(item, dict) and item.get("url")
        ]
    matches = payload.get("matches")
    if isinstance(matches, list):
        record["result"]["matches"] = [
            {"path": item.get("path"), "line": item.get("line")}
            for item in matches[:12]
            if isinstance(item, dict) and item.get("path") and item.get("line")
        ]
    files = payload.get("files")
    if isinstance(files, list):
        record["result"]["files"] = [
            {
                key: item[key]
                for key in (
                    "path",
                    "operation",
                    "additions",
                    "deletions",
                    "sha256",
                    "before_sha256",
                    "after_sha256",
                )
                if key in item
            }
            for item in files[:12]
            if isinstance(item, dict)
        ]
        if record["tool"] == "edit_file":
            before_sha256 = arguments.get("sha256")
            if isinstance(before_sha256, str) and before_sha256:
                record["result"]["before_sha256"] = before_sha256
            first = record["result"]["files"][0] if record["result"]["files"] else {}
            after_sha256 = first.get("after_sha256") or first.get("sha256")
            if isinstance(after_sha256, str) and after_sha256:
                record["result"]["after_sha256"] = after_sha256
    return record


def _receipt(group: TailGroup) -> TailGroup:
    calls = group.assistant.get("tool_calls") or []
    if group.state == "receipt" and not calls:
        return group
    execution_ids = iter(group.execution_ids)
    artifact_execution_ids = iter(group.artifact_execution_ids)
    results_by_call_id = {str(result.get("tool_call_id") or ""): result for result in group.results}
    receipts = []
    for call in calls:
        result = results_by_call_id.get(str(call.get("id") or ""), {})
        payload = _payload(result)
        receipts.append(
            _call_receipt(
                call,
                result,
                next(execution_ids, ""),
                next(artifact_execution_ids, "")
                if payload.get("artifact_id") or payload.get("artifact_path")
                else "",
            )
        )
    content: dict[str, Any] = {
        "context_record": "historical_tool_receipts",
        "reuse_as_tool_arguments": False,
        "calls": receipts,
    }
    note = str(group.assistant.get("content") or "").strip()
    if note:
        content["assistant_note"] = note[:1_000]
    assistant = {
        "role": "assistant",
        "content": json.dumps(content, ensure_ascii=False, separators=(",", ":")),
    }
    return group.model_copy(
        update={
            "state": "receipt",
            "assistant": assistant,
            "results": [],
            "token_count": serialized_tokens(
                [assistant, *group.internal_messages]
            ),
        },
        deep=True,
    )


def compact_tail(
    tail: ContextTail,
    *,
    fixed_tokens: int,
    input_limit: int,
    reserve_tokens: int,
    hot_tail_min_tokens: int,
    hot_tail_max_tokens: int,
    covered_through: int,
) -> ToolCompactionResult:
    original = tail.model_copy(deep=True)
    groups = [group.model_copy(deep=True) for group in tail.groups]
    before = tail_token_count(original)
    before_input = fixed_tokens + before
    trigger = max(0, input_limit - reserve_tokens)
    if before_input < trigger:
        return ToolCompactionResult(original, before, before, 0, 0, "none")
    reason = "hard_limit" if before_input > input_limit else "high_water"
    available_hot = input_limit - fixed_tokens - reserve_tokens
    if available_hot < hot_tail_min_tokens:
        raise ToolContextExhausted(
            "tool_context_exhausted: 固定上下文未给最近工具语义留下最小空间"
        )
    hot_budget = min(hot_tail_max_tokens, available_hot)
    hot_indices: set[int] = set()
    hot_tokens = 0
    for index in range(len(groups) - 1, -1, -1):
        group = groups[index]
        if group.state != "raw":
            continue
        if hot_indices and hot_tokens + group.token_count > hot_budget:
            break
        hot_indices.add(index)
        hot_tokens += group.token_count

    compacted = 0
    for index, group in enumerate(groups):
        if group.state != "raw" or group.seq > covered_through or index in hot_indices:
            continue
        receipt = _receipt(group)
        if receipt.token_count >= group.token_count:
            continue
        groups[index] = receipt
        compacted += 1

    current = tail_token_count(ContextTail(groups=groups))
    protected = sum(group.state == "raw" for group in groups)
    if fixed_tokens + current > input_limit:
        raise ToolContextExhausted("tool_context_exhausted: 最小工具投影超过模型输入硬上限")
    if not compacted:
        return ToolCompactionResult(original, before, before, 0, protected, "none")
    compacted_tail = ContextTail(groups=groups)
    return ToolCompactionResult(
        compacted_tail,
        before,
        current,
        compacted,
        protected,
        reason,
    )
