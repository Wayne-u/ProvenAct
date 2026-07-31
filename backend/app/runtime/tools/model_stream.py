from __future__ import annotations

import asyncio
from typing import Any

from app.runtime.tools.contracts import ToolDecisionClient
from app.runtime.tools.state import (
    AssistantStreamObserver,
    AssistantStreamUpdate,
    observe_assistant_stream_durably,
)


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
    try:
        return await client.tool_decision_with_usage(
            messages,
            definitions,
            thinking_effort=thinking_effort,
            tool_choice=tool_choice,
            max_tokens=max_tokens,
            on_text_snapshot=(
                (lambda text: observer(AssistantStreamUpdate("delta", text)))
                if observer
                else None
            ),
        )
    except asyncio.CancelledError:
        if observer:
            await observe_assistant_stream_durably(
                observer,
                AssistantStreamUpdate("finished", disposition="canceled"),
            )
        raise
    except Exception:
        if observer:
            await observer(AssistantStreamUpdate("finished", disposition="failed"))
        raise
