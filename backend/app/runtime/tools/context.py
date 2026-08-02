from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.runtime.context import serialized_tokens
from app.runtime.tools.contracts import ToolResultKind
from app.runtime.tools.state import ToolLoopState

TOOL_CONTEXT_RESERVE_TOKENS = 64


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
        while system_end < len(messages) and messages[system_end].get("role") == "system":
            system_end += 1
        history = messages[system_end:-1]
        self.fixed = [dict(message) for message in messages[:system_end]]
        self.history = self._history_turns(history)
        self.current = dict(messages[-1])
        self.head_inputs: list[dict[str, Any]] = []
        self.groups: list[ToolMessageGroup] = []
        self.max_context_tokens = max_context_tokens
        self.max_tool_tokens = max_tool_tokens
        self.ensure_within_limits()

    @staticmethod
    def _history_turns(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
        turns: list[list[dict[str, Any]]] = []
        current: list[dict[str, Any]] = []
        for message in messages:
            if message.get("role") == "user":
                if current:
                    ToolContextBuffer._validate_history_turn(current)
                    turns.append(current)
                current = [dict(message)]
            elif not current:
                raise ValueError("工具上下文历史必须从用户消息开始")
            else:
                current.append(dict(message))
        if current:
            ToolContextBuffer._validate_history_turn(current)
            turns.append(current)
        return turns

    @staticmethod
    def _validate_history_turn(turn: list[dict[str, Any]]) -> None:
        if (
            turn[0].get("role") != "user"
            or turn[-1].get("role") != "assistant"
            or turn[-1].get("tool_calls")
        ):
            raise ValueError("工具上下文中的历史消息不是完整轮次")
        pending: set[str] = set()
        for message in turn[1:]:
            role = message.get("role")
            if pending:
                if role != "tool":
                    raise ValueError("历史 Assistant 工具调用缺少完整结果")
                call_id = str(message.get("tool_call_id") or "")
                if call_id not in pending:
                    raise ValueError("历史 Tool Result 与 Assistant 调用不匹配")
                pending.remove(call_id)
                continue
            if role == "tool":
                raise ValueError("历史 Tool Result 缺少 Assistant 调用")
            calls = message.get("tool_calls") or []
            if calls:
                pending = {str(call.get("id") or "") for call in calls}
                if "" in pending or len(pending) != len(calls):
                    raise ValueError("历史 Assistant 工具调用 ID 无效")
        if pending:
            raise ValueError("历史 Assistant 工具调用缺少完整结果")

    @property
    def messages(self) -> list[dict[str, Any]]:
        return [
            *self.fixed,
            *(message for turn in self.history for message in turn),
            self.current,
            *self.head_inputs,
            *(message for group in self.groups for message in group.messages),
        ]

    @property
    def tool_tokens(self) -> int:
        return serialized_tokens([message for group in self.groups for message in group.messages])

    def add_group(
        self,
        assistant: dict[str, Any],
        results: list[dict[str, Any]],
        *,
        internal_messages: list[dict[str, Any]] | None = None,
        context_keys: set[str],
        kind: ToolResultKind,
    ) -> None:
        expected = {str(call.get("id") or "") for call in assistant.get("tool_calls") or []}
        actual = {str(result.get("tool_call_id") or "") for result in results}
        if not expected or "" in expected or expected != actual:
            raise ValueError("工具调用组缺少对应结果")
        internal = internal_messages or []
        if any(message.get("role") != "user" for message in internal):
            raise ValueError("工具调用组的内部上下文必须使用 user 消息")
        self.groups.append(
            ToolMessageGroup(
                [
                    dict(assistant),
                    *(dict(result) for result in results),
                    *(dict(message) for message in internal),
                ],
                frozenset(key for key in context_keys if key),
                kind,
            )
        )

    def add_head_inputs(self, messages: list[dict[str, Any]]) -> None:
        if any(message.get("role") != "user" for message in messages):
            raise ValueError("运行时边界输入必须使用 user 消息")
        self.head_inputs.extend(dict(message) for message in messages)

    def ensure_within_limits(self) -> None:
        total = serialized_tokens(self.messages)
        if self.tool_tokens > self.max_tool_tokens:
            raise ToolContextExhausted("tool_context_exhausted: 工具组超过运行的工具上下文硬上限")
        if total > self.max_context_tokens:
            raise ToolContextExhausted("tool_context_exhausted: 当前请求超过模型输入硬上限")


def build_context_buffer(
    state: ToolLoopState,
    *,
    max_context_tokens: int,
    max_tool_tokens: int,
) -> ToolContextBuffer:
    if state.context_epoch > 0:
        max_tool_tokens = max(
            max_tool_tokens,
            max(
                0,
                max_context_tokens
                - serialized_tokens(state.initial_messages)
                - TOOL_CONTEXT_RESERVE_TOKENS,
            ),
        )
    buffer = ToolContextBuffer(
        state.initial_messages,
        max_context_tokens=max_context_tokens,
        max_tool_tokens=max_tool_tokens,
    )
    buffer.add_head_inputs(state.head_inputs)
    for group in state.groups:
        buffer.add_group(
            group["assistant"],
            group["results"],
            internal_messages=group.get("internal_messages") or [],
            context_keys=set(group.get("context_keys") or []),
            kind=group["kind"],
        )
    return buffer


def state_context_capacity(state: ToolLoopState, fallback: int) -> int:
    if state.input_limit and state.tool_schema_tokens:
        return state.input_limit - state.tool_schema_tokens
    return fallback


def visible_context_keys(state: ToolLoopState) -> frozenset[str]:
    return frozenset(
        key
        for group in state.groups
        for key in group.get("context_keys") or []
        if key
    )
