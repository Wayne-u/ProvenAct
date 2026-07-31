from __future__ import annotations

from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import dataclass
from typing import Any


TextSnapshotObserver = Callable[[str], Awaitable[None]]


def _member(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


@dataclass(frozen=True)
class StreamedCompletion:
    message: dict[str, Any]
    usage: Any
    finish_reason: str
    reasoning_content: str


async def collect_chat_completion(
    stream: AsyncIterable[Any],
    *,
    visible_text: Callable[[str], str],
    on_text_snapshot: TextSnapshotObserver,
) -> StreamedCompletion:
    content_chunks: list[str] = []
    reasoning_chunks: list[str] = []
    tool_calls: dict[int, dict[str, Any]] = {}
    last_visible = ""
    usage: Any = None
    finish_reason = ""

    async for chunk in stream:
        chunk_usage = _member(chunk, "usage")
        if chunk_usage is not None:
            usage = chunk_usage
        for choice in _member(chunk, "choices", []) or []:
            finish_reason = _member(choice, "finish_reason") or finish_reason
            delta = _member(choice, "delta")
            if delta is None:
                continue
            text = _member(delta, "content")
            if isinstance(text, str) and text:
                content_chunks.append(text)
                projected = visible_text("".join(content_chunks))
                if projected != last_visible:
                    last_visible = projected
                    await on_text_snapshot(projected)
            reasoning = _member(delta, "reasoning_content")
            if not reasoning:
                reasoning = _member(_member(delta, "model_extra", {}), "reasoning_content")
            if isinstance(reasoning, str) and reasoning:
                reasoning_chunks.append(reasoning)
            for position, call_delta in enumerate(_member(delta, "tool_calls", []) or []):
                index = _member(call_delta, "index", position)
                call = tool_calls.setdefault(
                    int(index),
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                call["id"] += _member(call_delta, "id", "") or ""
                call["type"] = _member(call_delta, "type") or call["type"]
                function = _member(call_delta, "function")
                if function is not None:
                    call["function"]["name"] += _member(function, "name", "") or ""
                    call["function"]["arguments"] += _member(function, "arguments", "") or ""

    content = "".join(content_chunks)
    reasoning_content = "".join(reasoning_chunks)
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if reasoning_content:
        message["reasoning_content"] = reasoning_content
    if tool_calls:
        message["tool_calls"] = [tool_calls[index] for index in sorted(tool_calls)]
    return StreamedCompletion(message, usage, finish_reason, reasoning_content)
