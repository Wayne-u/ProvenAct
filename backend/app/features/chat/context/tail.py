from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.runtime.context import serialized_tokens


class TailGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seq: int = Field(ge=1)
    assistant: dict[str, Any]
    results: list[dict[str, Any]] = Field(default_factory=list)
    internal_messages: list[dict[str, Any]] = Field(default_factory=list)
    context_keys: list[str] = Field(default_factory=list)
    kind: Literal["file_change", "execution", "evidence", "control", "text"]
    tool_names: list[str] = Field(min_length=1)
    token_count: int = Field(ge=0)
    execution_ids: list[str] = Field(default_factory=list)
    artifact_execution_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_tool_pairing(self) -> "TailGroup":
        if self.assistant.get("role") != "assistant":
            raise ValueError("Tail 组必须以 assistant 工具调用开始")
        if len(set(self.artifact_execution_ids)) != len(self.artifact_execution_ids):
            raise ValueError("Tail 组包含重复 Artifact Execution")
        if len(set(self.execution_ids)) != len(self.execution_ids):
            raise ValueError("Tail 组包含重复 Tool Execution")
        if any(message.get("role") != "user" for message in self.internal_messages):
            raise ValueError("Tail 组内部上下文必须使用 user 消息")
        calls = self.assistant.get("tool_calls") or []
        call_ids = [str(call.get("id") or "") for call in calls]
        result_ids = [str(result.get("tool_call_id") or "") for result in self.results]
        if not call_ids or any(not call_id for call_id in call_ids):
            raise ValueError("Tail 组包含无 ID 的工具调用")
        if sorted(call_ids) != sorted(result_ids):
            raise ValueError("Tail 组的工具调用与结果不完整")
        names = [str((call.get("function") or {}).get("name") or "") for call in calls]
        if names != self.tool_names or any(not name for name in names):
            raise ValueError("Tail 组的工具名称与 Assistant 调用不一致")
        actual_tokens = serialized_tokens(
            [self.assistant, *self.results, *self.internal_messages]
        )
        if self.token_count != actual_tokens:
            raise ValueError("Tail 组 token_count 与序列化内容不一致")
        return self


class ContextTail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    groups: list[TailGroup] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_sequence(self) -> "ContextTail":
        sequences = [group.seq for group in self.groups]
        if sequences != sorted(set(sequences)):
            raise ValueError("Tail 组序号必须严格递增且唯一")
        return self


EMPTY_CONTEXT_TAIL = ContextTail().model_dump_json()


@dataclass(frozen=True)
class ExecutionRef:
    id: str
    has_artifact: bool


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
        internal = [dict(item) for item in source.get("internal_messages") or []]
        seq = int(source.get("seq") or previous_seq + 1)
        previous_seq = seq
        call_ids = [str(call.get("id") or "") for call in assistant.get("tool_calls") or []]
        execution_ids = [
            execution_refs[call_id].id
            for call_id in call_ids
            if call_id in execution_refs
        ]
        tail_groups.append(
            TailGroup(
                seq=seq,
                assistant=assistant,
                results=results,
                internal_messages=internal,
                context_keys=sorted(set(source.get("context_keys") or [])),
                kind=source["kind"],
                tool_names=_tool_names(assistant),
                token_count=serialized_tokens([assistant, *results, *internal]),
                execution_ids=execution_ids,
                artifact_execution_ids=[
                    execution_refs[call_id].id
                    for call_id in call_ids
                    if call_id in execution_refs
                    and execution_refs[call_id].has_artifact
                ],
            )
        )
    return ContextTail(groups=tail_groups)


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
