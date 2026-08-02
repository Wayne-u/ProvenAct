from __future__ import annotations

from typing import Any, Literal


ToolErrorCode = Literal[
    "INVALID_ARGUMENT",
    "PATH_NOT_FOUND",
    "RANGE_INVALID",
    "NOT_TEXT_FILE",
    "RESOURCE_NOT_READ",
    "RESOURCE_CHANGED",
    "SKILL_CONTEXT_BARRIER",
    "MULTIPLE_SKILLS_IN_BATCH",
    "CAPABILITY_UNAVAILABLE",
    "WRONG_TRANSPORT",
    "POLICY_DENIED",
    "TIMEOUT",
    "TASK_NOT_FOUND",
    "WORKSPACE_BUSY",
    "ARTIFACT_NOT_FOUND",
    "NO_PROGRESS",
    "EXECUTION_FAILED",
]


class ToolFailure(ValueError):
    """A structured failure that can be returned to the model."""

    def __init__(
        self,
        message: str,
        *,
        code: ToolErrorCode = "INVALID_ARGUMENT",
        retryable: bool = True,
        details: dict[str, Any] | None = None,
    ) -> None:
        if not message.strip():
            raise ValueError("工具失败必须包含消息")
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.details = dict(details or {})
