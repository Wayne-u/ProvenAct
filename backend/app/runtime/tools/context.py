from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.ingestion.chunking import token_count
from app.runtime.context import serialized_tokens
from app.runtime.tools.artifacts import render_tool_receipt
from app.runtime.tools.contracts import ToolResultKind


@dataclass(frozen=True)
class ToolMessageGroup:
    messages: list[dict[str, Any]]
    context_keys: frozenset[str]
    kind: ToolResultKind


class ToolContextBuffer:
    def __init__(
        self,
        messages: list[dict[str, Any]],
        *,
        max_context_tokens: int,
        max_tool_tokens: int,
        protected_history_turns: int = 2,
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
        self.protected_history_turns = protected_history_turns
        self._fit()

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
        return sum(
            token_count(str(message.get("content") or ""))
            for group in self.groups
            for message in group.messages
            if message.get("role") == "tool"
        )

    @property
    def current_tokens(self) -> int:
        return serialized_tokens([
            self.current,
            *(message for group in self.groups for message in group.messages),
        ])

    @property
    def ratio(self) -> float:
        return serialized_tokens(self.messages) / self.max_context_tokens

    def receipt_consumed_groups(self, threshold: float) -> bool:
        if self.ratio < threshold or not self.groups:
            return False
        newest_keys: set[str] = set()
        retained: list[ToolMessageGroup] = []
        for group in reversed(self.groups):
            if group.context_keys and group.context_keys <= newest_keys:
                continue
            newest_keys.update(group.context_keys)
            retained.append(group)
        compacted = []
        for group in reversed(retained):
            messages = [dict(group.messages[0])]
            messages.extend(
                {
                    **message,
                    "content": render_tool_receipt(str(message.get("content") or "")),
                }
                for message in group.messages[1:]
            )
            compacted.append(ToolMessageGroup(messages, group.context_keys, group.kind))
        self.groups = compacted
        return True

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
        self._fit()

    def _fit(self) -> None:
        while (
            serialized_tokens(self.messages) > self.max_context_tokens
            or self.tool_tokens > self.max_tool_tokens
        ):
            if (
                serialized_tokens(self.messages) > self.max_context_tokens
                and len(self.history) > self.protected_history_turns
            ):
                self.history.pop(0)
                continue
            candidate = self._eviction_candidate()
            if candidate is None:
                raise ValueError("当前工具调用组超过可用上下文空间")
            self.groups.pop(candidate)

    def _eviction_candidate(self) -> int | None:
        if len(self.groups) <= 1:
            return None
        newest_keys: set[str] = set()
        superseded: list[int] = []
        for index in range(len(self.groups) - 1, -1, -1):
            keys = self.groups[index].context_keys
            if keys and keys <= newest_keys:
                superseded.append(index)
            newest_keys.update(keys)
        if superseded:
            return min(superseded)
        priorities = {
            "file_change": 0,
            "execution": 0,
            "control": 1,
            "text": 1,
            "evidence": 2,
        }
        return min(
            range(len(self.groups) - 1),
            key=lambda index: (priorities[self.groups[index].kind], index),
        )
