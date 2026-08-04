from __future__ import annotations

import asyncio
from typing import Any, Literal

from app.runtime.tools.contracts import ToolDecisionClient
from app.runtime.tools.state import (
    FINAL_ANSWER_STREAM_MARKER,
    AssistantStreamObserver,
    AssistantStreamUpdate,
    observe_assistant_stream_durably,
)


_FINAL_ANSWER_STREAM_END_MARKER = "</provenact-final-answer>"
GUIDANCE_INTERRUPT = "guidance"


def _without_final_answer_end_marker(text: str) -> str:
    candidate = text.rstrip()
    start = candidate.rfind("<")
    if start < 0 or not _FINAL_ANSWER_STREAM_END_MARKER.startswith(candidate[start:]):
        return text
    if candidate[start:] == "<" and start and not candidate[start - 1].isspace():
        return text
    return candidate[:start].rstrip()


def _stream_content(text: str) -> tuple[Literal["pending", "progress", "answer"], str]:
    candidate = text.lstrip()
    if not candidate or (
        FINAL_ANSWER_STREAM_MARKER.startswith(candidate)
        and candidate != FINAL_ANSWER_STREAM_MARKER
    ):
        return "pending", ""
    if candidate.startswith(FINAL_ANSWER_STREAM_MARKER):
        answer = candidate.removeprefix(FINAL_ANSWER_STREAM_MARKER).lstrip()
        return "answer", _without_final_answer_end_marker(answer)
    return "progress", text


async def request_tool_decision(
    client: ToolDecisionClient,
    messages: list[dict[str, Any]],
    definitions: list[dict[str, Any]],
    *,
    thinking_effort: str,
    tool_choice: str,
    max_tokens: int,
    observer: AssistantStreamObserver | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if observer:
        await observer(AssistantStreamUpdate("started"))

    async def observe_snapshot(text: str) -> None:
        if not observer:
            return
        route, visible = _stream_content(text)
        if route == "pending":
            return
        await observer(
            AssistantStreamUpdate(
                "delta",
                visible,
                "answer" if route == "answer" else "streaming",
            )
        )

    try:
        decision, usage = await client.tool_decision_with_usage(
            messages,
            definitions,
            thinking_effort=thinking_effort,
            tool_choice=tool_choice,
            max_tokens=max_tokens,
            on_text_snapshot=observe_snapshot if observer else None,
        )
        route, content = _stream_content(str(decision.get("content") or ""))
        return {**decision, "content": content, "_content_route": route}, usage
    except asyncio.CancelledError as exc:
        if observer:
            await observe_assistant_stream_durably(
                observer,
                AssistantStreamUpdate(
                    "finished",
                    disposition=(
                        "continued" if exc.args == (GUIDANCE_INTERRUPT,) else "canceled"
                    ),
                ),
            )
        raise
    except Exception:
        if observer:
            await observer(AssistantStreamUpdate("finished", disposition="failed"))
        raise
