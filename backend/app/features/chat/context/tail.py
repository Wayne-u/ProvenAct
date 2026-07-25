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
    reason: Literal["none", "soft_pressure", "mandatory_pressure", "hard_limit"]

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
        seq = int(source.get("seq") or previous_seq + 1)
        previous_seq = seq
        call_ids = [str(call.get("id") or "") for call in assistant.get("tool_calls") or []]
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
                context_keys=sorted(set(source.get("context_keys") or [])),
                kind=source["kind"],
                tool_names=tool_names,
                token_count=serialized_tokens([assistant, *results]),
                artifact_execution_ids=artifact_execution_ids,
            )
        )
    return ContextTail(groups=tail_groups)


def apply_tail_to_state(tail: ContextTail, groups: list[dict[str, Any]]) -> None:
    groups[:] = [group.model_dump(mode="json") for group in tail.groups]


def tail_token_count(tail: ContextTail) -> int:
    return serialized_tokens(
        [message for group in tail.groups for message in (group.assistant, *group.results)]
    )


def project_tail_after_handoff(
    tail: ContextTail,
    *,
    covered_through: int,
    recent_groups: int,
) -> ContextTail:
    recent_sequences = {group.seq for group in tail.groups[-recent_groups:]}
    return ContextTail(
        groups=[
            group
            for group in tail.groups
            if group.seq > covered_through or group.seq in recent_sequences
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


def _failed(group: TailGroup) -> bool:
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


def _resource_keys(group: TailGroup) -> set[str]:
    keys = set(group.context_keys)
    for record in _receipt_records(group):
        name = str(record.get("tool") or "")
        path = record.get("path")
        if name in {"edit_file", "read_file"} and isinstance(path, str) and path:
            keys.add(f"workspace:file:{path.casefold()}")
    for call in group.assistant.get("tool_calls") or []:
        function = call.get("function") or {}
        name = str(function.get("name") or "")
        try:
            arguments = json.loads(str(function.get("arguments") or "{}"))
        except json.JSONDecodeError:
            continue
        if not isinstance(arguments, dict):
            continue
        path = arguments.get("path")
        if name in {"edit_file", "read_file"} and isinstance(path, str) and path:
            keys.add(f"workspace:file:{path.casefold()}")
    return keys


def _protected_indices(groups: list[TailGroup], recent_count: int) -> set[int]:
    protected = set(range(max(0, len(groups) - recent_count), len(groups)))

    successful_keys: set[str] = set()
    for index in range(len(groups) - 1, -1, -1):
        group = groups[index]
        keys = _resource_keys(group)
        if _failed(group):
            if not keys or not keys <= successful_keys:
                protected.add(index)
        else:
            successful_keys.update(keys)

    latest_verification = max(
        (
            index
            for index, group in enumerate(groups)
            if group.kind == "execution" and not _failed(group)
        ),
        default=-1,
    )
    protected.update(
        index
        for index, group in enumerate(groups)
        if group.kind == "file_change" and index > latest_verification
    )
    return protected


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
) -> dict[str, Any]:
    function = call.get("function") or {}
    arguments = _call_arguments(call)
    record: dict[str, Any] = {
        "tool": str(function.get("name") or ""),
        "result": json.loads(
            render_tool_receipt(
                str(result.get("content") or ""),
                execution_id=execution_id,
            )
        ),
    }
    for key in ("operation", "path", "cwd"):
        value = arguments.get(key)
        if isinstance(value, str) and value:
            record[key] = value
    for key in ("command", "query"):
        value = arguments.get(key)
        if isinstance(value, str) and value:
            record[f"{key}_excerpt"] = value[:500]
            if len(value) > 500:
                record[f"{key}_chars"] = len(value)
    return record


def _receipt(group: TailGroup) -> TailGroup:
    calls = group.assistant.get("tool_calls") or []
    if group.state == "receipt" and not calls:
        return group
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
                (
                    next(artifact_execution_ids, "")
                    if payload.get("artifact_id") or payload.get("artifact_path")
                    else ""
                ),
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
            "token_count": serialized_tokens([assistant]),
        },
        deep=True,
    )


def compact_tail(
    tail: ContextTail,
    *,
    fixed_tokens: int,
    soft_limit: int,
    target_limit: int,
    mandatory_limit: int,
    hard_limit: int,
    recent_protected_groups: int,
    minimum_savings_ratio: float,
) -> ToolCompactionResult:
    original = tail.model_copy(deep=True)
    groups = [group.model_copy(deep=True) for group in tail.groups]
    before = tail_token_count(original)
    before_input = fixed_tokens + before
    protected = _protected_indices(groups, recent_protected_groups)
    if before_input > hard_limit:
        reason = "hard_limit"
    elif before_input >= mandatory_limit:
        reason = "mandatory_pressure"
    elif before_input >= soft_limit:
        reason = "soft_pressure"
    else:
        return ToolCompactionResult(original, before, before, 0, len(protected), "none")

    target_tail_tokens = max(0, target_limit - fixed_tokens)
    compacted = 0
    current = before

    def compact(indices: list[int]) -> None:
        nonlocal compacted, current
        for index in indices:
            if current <= target_tail_tokens:
                break
            receipt = _receipt(groups[index])
            if receipt.token_count >= groups[index].token_count:
                continue
            groups[index] = receipt
            current = tail_token_count(ContextTail(groups=groups))
            compacted += 1

    compact([index for index in range(len(groups)) if index not in protected])
    if reason != "soft_pressure" and current > target_tail_tokens:
        compact(sorted(protected))

    savings_ratio = (before - current) / before if before else 0
    if reason == "soft_pressure" and savings_ratio < minimum_savings_ratio:
        return ToolCompactionResult(original, before, before, 0, len(protected), "none")
    if fixed_tokens + current > hard_limit:
        raise ToolContextExhausted("tool_context_exhausted: 最小工具投影超过模型输入硬上限")
    if not compacted:
        return ToolCompactionResult(original, before, before, 0, len(protected), "none")
    compacted_tail = ContextTail(groups=groups)
    return ToolCompactionResult(
        compacted_tail,
        before,
        current,
        compacted,
        len(protected),
        reason,
    )
