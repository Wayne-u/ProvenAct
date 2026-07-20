from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.runtime.context import serialized_tokens
from app.runtime.tools.contracts import ToolResultKind


@dataclass(frozen=True)
class ToolMessageGroup:
    messages: list[dict[str, Any]]
    context_keys: frozenset[str]
    kind: ToolResultKind


class ToolContextExhausted(RuntimeError):
    pass


class ToolContextBuffer:
    def __init__(
        self,
        messages: list[dict[str, Any]],
        *,
        max_context_tokens: int,
        max_tool_tokens: int,
    ):
        if not messages or messages[-1].get("role") != "user":
            raise ValueError("工具上下文必须以当前用户消息结束")
        system_end = 0
        while (
            system_end < len(messages)
            and messages[system_end].get("role") == "system"
        ):
            system_end += 1
        history = messages[system_end:-1]
        if len(history) % 2 or any(
            message.get("role") != ("user" if index % 2 == 0 else "assistant")
            for index, message in enumerate(history)
        ):
            raise ValueError("工具上下文中的历史消息不是完整轮次")
        self.fixed = [dict(message) for message in messages[:system_end]]
        self.history = [
            [dict(history[index]), dict(history[index + 1])]
            for index in range(0, len(history), 2)
        ]
        self.current = dict(messages[-1])
        self.groups: list[ToolMessageGroup] = []
        self.max_context_tokens = max_context_tokens
        self.max_tool_tokens = max_tool_tokens
        self.ensure_within_limits()

    @property
    def messages(self) -> list[dict[str, Any]]:
        return [
            *self.fixed,
            *(message for turn in self.history for message in turn),
            self.current,
            *(message for group in self.groups for message in group.messages),
        ]

    @property
    def tool_tokens(self) -> int:
        return serialized_tokens([
            message for group in self.groups for message in group.messages
        ])

    def add_group(
        self,
        assistant: dict[str, Any],
        results: list[dict[str, Any]],
        *,
        context_keys: set[str],
        kind: ToolResultKind,
    ) -> None:
        expected = {
            str(call.get("id") or "") for call in assistant.get("tool_calls") or []
        }
        actual = {str(result.get("tool_call_id") or "") for result in results}
        if not expected or expected != actual:
            raise ValueError("工具调用组缺少对应结果")
        self.groups.append(
            ToolMessageGroup(
                [dict(assistant), *(dict(result) for result in results)],
                frozenset(key for key in context_keys if key),
                kind,
            )
        )

    def ensure_within_limits(self) -> None:
        total = serialized_tokens(self.messages)
        if self.tool_tokens > self.max_tool_tokens:
            raise ToolContextExhausted(
                "tool_context_exhausted: 工具组超过运行的工具上下文硬上限"
            )
        if total > self.max_context_tokens:
            raise ToolContextExhausted(
                "tool_context_exhausted: 当前请求超过模型输入硬上限"
            )
