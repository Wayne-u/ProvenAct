from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.runtime.context import serialized_tokens
from app.runtime.tools.artifacts import render_tool_receipt
from app.runtime.tools.context import ToolContextExhausted

from .memory import ContextTail, TailGroup


@dataclass(frozen=True)
class ExecutionRef:
    id: str
    has_artifact: bool


@dataclass(frozen=True)
class MicroCompactionResult:
    tail: ContextTail
    before_tokens: int
    after_tokens: int
    compacted_groups: int
    protected_groups: int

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
            execution_refs[call_id].id
            for call_id in call_ids
            if call_id in execution_refs and execution_refs[call_id].has_artifact
        ]
        tail_groups.append(
            TailGroup(
                seq=seq,
                state=str(source.get("state") or "raw"),
                assistant=assistant,
                results=results,
                context_keys=sorted(set(source.get("context_keys") or [])),
                kind=source["kind"],
                tool_names=_tool_names(assistant),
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


def _payload(result: dict[str, Any]) -> dict[str, Any]:
    content = result.get("content")
    if not isinstance(content, str):
        return {}
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _failed(group: TailGroup) -> bool:
    for result in group.results:
        payload = _payload(result)
        if payload.get("status") in {"failed", "denied"}:
            return True
        if payload.get("is_error") is True:
            return True
        exit_code = payload.get("exit_code")
        if isinstance(exit_code, int) and exit_code != 0:
            return True
    return False


def _protected_indices(groups: list[TailGroup], recent_count: int) -> set[int]:
    protected = set(range(max(0, len(groups) - recent_count), len(groups)))

    successful_names: set[str] = set()
    for index in range(len(groups) - 1, -1, -1):
        group = groups[index]
        if _failed(group):
            if not set(group.tool_names) <= successful_names:
                protected.add(index)
        else:
            successful_names.update(group.tool_names)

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


def _superseded_indices(groups: list[TailGroup]) -> set[int]:
    seen: set[str] = set()
    superseded: set[int] = set()
    for index in range(len(groups) - 1, -1, -1):
        keys = set(groups[index].context_keys)
        if keys and keys <= seen:
            superseded.add(index)
        seen.update(keys)
    return superseded


def _compact_edit_arguments(
    call: dict[str, Any],
    result: dict[str, Any] | None,
) -> str | None:
    function = call.get("function")
    if not isinstance(function, dict) or function.get("name") != "edit_file" or not result:
        return None
    payload = _payload(result)
    if payload.get("status") in {"failed", "denied"} or payload.get("is_error") is True:
        return None
    files = payload.get("files")
    if not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict):
        return None
    file = files[0]
    path = file.get("path")
    operation = file.get("operation")
    sha256 = file.get("sha256")
    if (
        not isinstance(path, str)
        or not path
        or operation not in {"create", "overwrite", "replace"}
        or not isinstance(sha256, str)
        or len(sha256) != 64
    ):
        return None
    try:
        arguments = json.loads(str(function.get("arguments") or ""))
    except json.JSONDecodeError:
        return None
    if not isinstance(arguments, dict) or arguments.get("operation") != operation:
        return None
    return json.dumps(
        {
            "operation": operation,
            "path": path,
            "sha256": sha256,
            "audit": "tool_execution",
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _receipt_assistant(group: TailGroup) -> dict[str, Any]:
    assistant = dict(group.assistant)
    results_by_call_id = {str(result.get("tool_call_id") or ""): result for result in group.results}
    calls: list[dict[str, Any]] = []
    for source in assistant.get("tool_calls") or []:
        call = dict(source)
        call_id = str(call.get("id") or "")
        compact_arguments = _compact_edit_arguments(
            call,
            results_by_call_id.get(call_id),
        )
        if compact_arguments is not None:
            call["function"] = {
                **dict(call["function"]),
                "arguments": compact_arguments,
            }
        calls.append(call)
    assistant["tool_calls"] = calls
    return assistant


def microcompaction_triggered(
    tail: ContextTail,
    *,
    trigger_tokens: int,
    trigger_calls: int,
    recent_protected_groups: int,
    hard_limit: int,
) -> bool:
    groups = tail.groups
    protected = _protected_indices(groups, recent_protected_groups)
    compactable_calls = sum(
        len(group.tool_names)
        for index, group in enumerate(groups)
        if group.state == "raw" and index not in protected
    )
    raw_tokens = serialized_tokens(
        [
            message
            for group in groups
            if group.state == "raw"
            for message in (group.assistant, *group.results)
        ]
    )
    return (
        raw_tokens >= trigger_tokens
        or compactable_calls >= trigger_calls
        or tail_token_count(tail) > hard_limit
    )


def _receipt(group: TailGroup) -> TailGroup:
    artifact_execution_ids = iter(group.artifact_execution_ids)
    results = []
    for result in group.results:
        content = str(result.get("content") or "")
        payload = _payload(result)
        execution_id = (
            next(artifact_execution_ids, "")
            if payload.get("artifact_id") or payload.get("artifact_path")
            else ""
        )
        results.append(
            {
                **result,
                "content": render_tool_receipt(content, execution_id=execution_id),
            }
        )
    assistant = _receipt_assistant(group)
    return group.model_copy(
        update={
            "state": "receipt",
            "assistant": assistant,
            "results": results,
            "token_count": serialized_tokens([assistant, *results]),
        },
        deep=True,
    )


def microcompact_tail(
    tail: ContextTail,
    *,
    trigger_tokens: int,
    trigger_calls: int,
    target_tokens: int,
    recent_protected_groups: int,
    minimum_savings: int,
    hard_limit: int,
) -> MicroCompactionResult:
    original = tail.model_copy(deep=True)
    groups = [group.model_copy(deep=True) for group in tail.groups]
    before = tail_token_count(original)
    protected = _protected_indices(groups, recent_protected_groups)
    candidates = [
        index
        for index, group in enumerate(groups)
        if group.state == "raw" and index not in protected
    ]
    if not microcompaction_triggered(
        original,
        trigger_tokens=trigger_tokens,
        trigger_calls=trigger_calls,
        recent_protected_groups=recent_protected_groups,
        hard_limit=hard_limit,
    ):
        return MicroCompactionResult(original, before, before, 0, len(protected))

    superseded = _superseded_indices(groups)
    candidates.sort(key=lambda index: (index not in superseded, index))
    compacted = 0
    current = before
    for index in candidates:
        if current <= target_tokens:
            break
        receipt = _receipt(groups[index])
        if receipt.token_count >= groups[index].token_count:
            continue
        groups[index] = receipt
        current = tail_token_count(ContextTail(groups=groups))
        compacted += 1

    savings = before - current
    if before <= hard_limit and savings < minimum_savings:
        return MicroCompactionResult(original, before, before, 0, len(protected))
    if current > hard_limit:
        raise ToolContextExhausted("tool_context_exhausted: 受保护工具组使 Tail 无法降至硬上限")
    compacted_tail = ContextTail(groups=groups)
    return MicroCompactionResult(
        compacted_tail,
        before,
        current,
        compacted,
        len(protected),
    )
