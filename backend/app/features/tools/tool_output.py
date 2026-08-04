from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, Field
from sqlalchemy import select

from ...core.config import AGENT_TOOL_OUTPUT_PAGE_MAX_CHARS, get_settings
from ...persistence.database import SessionLocal
from ...runtime.tools.artifacts import resolve_artifact
from ...runtime.tools.contracts import (
    DisplayField,
    ToolContext,
    ToolResult,
    ToolSpec,
)
from ...runtime.tools.errors import ToolFailure
from ..chat.context.models import ContextArtifact
from ..chat.runs.models import ConversationRun, ToolExecution


class ReadToolOutputInput(BaseModel):
    execution_id: str = Field(min_length=1, max_length=36)
    offset: int = Field(default=0, ge=0)
    max_chars: int = Field(
        default_factory=lambda: get_settings().agent_tool_output_page_chars,
        ge=1,
        le=AGENT_TOOL_OUTPUT_PAGE_MAX_CHARS,
    )


async def read_tool_output(context: ToolContext, value: BaseModel) -> ToolResult:
    params = ReadToolOutputInput.model_validate(value)
    with SessionLocal() as session:
        current = session.get(ConversationRun, context.run_id)
        execution = session.get(ToolExecution, params.execution_id)
        source = session.get(ConversationRun, execution.run_id) if execution else None
        if (
            not current
            or not execution
            or not source
            or source.conversation_id != current.conversation_id
            or source.branch_id != current.branch_id
        ):
            raise ToolFailure(
                "工具输出不存在或不属于当前会话分支",
                code="ARTIFACT_NOT_FOUND",
                retryable=False,
            )
        result = json.loads(execution.result_json or "{}")
        storage_key = str(result.get("artifact_path") or "")
        artifact = session.scalar(
            select(ContextArtifact).where(
                ContextArtifact.conversation_id == current.conversation_id,
                ContextArtifact.storage_key == storage_key,
            )
        ) if storage_key else None
        if storage_key and not artifact:
            raise ToolFailure(
                "工具输出 Artifact 记录不存在",
                code="ARTIFACT_NOT_FOUND",
                retryable=False,
            )
        if artifact and not (
            artifact.media_type.startswith("text/")
            or artifact.media_type == "application/json"
        ):
            raise ToolFailure(
                f"工具输出 Artifact 是 {artifact.media_type} 二进制文件，不能分页读取文本"
            )
        expected_sha = artifact.sha256 if artifact else hashlib.sha256(
            execution.result_json.encode("utf-8")
        ).hexdigest()
        stored_result = execution.result_json

    if artifact:
        path = resolve_artifact(storage_key)
        if not path.is_file():
            raise ToolFailure(
                "工具输出 Artifact 不存在",
                code="ARTIFACT_NOT_FOUND",
                retryable=False,
            )
        raw = path.read_bytes()
    else:
        raw = stored_result.encode("utf-8")
    actual_sha = hashlib.sha256(raw).hexdigest()
    if actual_sha != expected_sha:
        raise ToolFailure("工具输出 Artifact 校验失败", retryable=False)
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolFailure("工具输出 Artifact 不是 UTF-8 文本", retryable=False) from exc
    total = len(content)
    if params.offset > total:
        raise ToolFailure("offset 超出工具输出范围")
    end = min(total, params.offset + params.max_chars)
    data = {
        "execution_id": params.execution_id,
        "content": content[params.offset:end],
        "offset": params.offset,
        "next_offset": end,
        "total_chars": total,
        "sha256": actual_sha,
        "complete": end == total,
    }
    return ToolResult(
        data,
        f"读取持久化工具输出字符 {params.offset}-{end} / {total}",
        [
            DisplayField("工具执行", params.execution_id),
            DisplayField("字符范围", f"{params.offset}-{end} / {total}"),
        ],
        model_payload=data,
        context_key=(
            f"tool-output:{params.execution_id}:{actual_sha}:"
            f"{params.offset}:{params.max_chars}"
        ),
    )


def _fields(value: BaseModel) -> list[DisplayField]:
    params = ReadToolOutputInput.model_validate(value)
    return [
        DisplayField("工具执行", params.execution_id),
        DisplayField("起始字符", str(params.offset)),
        DisplayField("最大字符", str(params.max_chars)),
    ]


def tool_output_tool() -> ToolSpec:
    return ToolSpec(
        "read_tool_output",
        "读取完整工具输出",
        (
            "使用本次 Run 工具结果真实返回的 execution_id，分页读取当前会话分支中已保存的"
            "完整工具 Artifact；使用返回的 next_offset 连续读取，不得猜测、跳页或复用其他"
            " Run、会话分支的句柄。"
        ),
        ReadToolOutputInput,
        read_tool_output,
        _fields,
        result_kind="evidence",
    )
