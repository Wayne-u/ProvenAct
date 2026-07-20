from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.ingestion.chunking import token_count


class TailGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seq: int = Field(ge=1)
    state: Literal["raw", "receipt"] = "raw"
    assistant: dict[str, Any]
    results: list[dict[str, Any]] = Field(min_length=1)
    context_keys: list[str] = Field(default_factory=list)
    kind: Literal["file_change", "execution", "evidence", "control", "text"]
    tool_names: list[str] = Field(min_length=1)
    token_count: int = Field(ge=0)
    artifact_execution_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_tool_pairing(self) -> "TailGroup":
        if self.assistant.get("role") != "assistant":
            raise ValueError("Tail 组必须以 assistant 工具调用开始")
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
        if len(set(self.artifact_execution_ids)) != len(self.artifact_execution_ids):
            raise ValueError("Tail 组包含重复 Artifact Execution")
        actual_tokens = token_count(
            json.dumps(
                [self.assistant, *self.results],
                ensure_ascii=False,
                separators=(",", ":"),
            )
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


class RunHandoff(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    current_objective: str = ""
    constraints: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    completed: list[str] = Field(default_factory=list)
    changed_files: list[str] = Field(default_factory=list)
    verification: list[str] = Field(default_factory=list)
    errors_and_corrections: list[str] = Field(default_factory=list)
    open_issues: list[str] = Field(default_factory=list)
    next_actions: list[str] = Field(default_factory=list)
    artifact_execution_ids: list[str] = Field(default_factory=list)
    source_group_seq: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_unique_references(self) -> "RunHandoff":
        if len(set(self.artifact_execution_ids)) != len(self.artifact_execution_ids):
            raise ValueError("Handoff 包含重复 Artifact Execution")
        return self


EMPTY_CONTEXT_TAIL = ContextTail().model_dump_json()
EMPTY_RUN_HANDOFF = RunHandoff().model_dump_json()


def context_digest(
    *,
    generation_id: str,
    message_seq: int,
    tail_json: str,
    handoff_json: str,
) -> str:
    tail = ContextTail.model_validate_json(tail_json).model_dump(mode="json")
    handoff = RunHandoff.model_validate_json(handoff_json).model_dump(mode="json")
    payload = json.dumps(
        {
            "generation_id": generation_id,
            "message_seq": message_seq,
            "tail": tail,
            "handoff": handoff,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
