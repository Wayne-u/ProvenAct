from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from app.runtime.tools.contracts import InvokedTool, ToolContext
from app.runtime.tools.execution_profile import ToolExecutionProfile
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.prepared import PreparedToolCall
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import ToolActivity, ToolObserver


@dataclass(frozen=True)
class ScheduledCall:
    call_id: str
    name: str
    arguments: dict[str, Any]
    prepared: PreparedToolCall
    preflight_context: dict[str, Any] | None
    execution_profile: ToolExecutionProfile


@dataclass(frozen=True)
class InvocationOutcome:
    invoked: InvokedTool | None = None
    failure: ToolFailure | None = None


async def invoke_calls(
    runtime: ToolRuntime,
    context: ToolContext,
    calls: list[ScheduledCall],
    *,
    max_parallel: int,
    observer: ToolObserver,
) -> list[InvocationOutcome]:
    if not 1 <= max_parallel <= 8:
        raise ValueError("工具并发数必须在 1 到 8 之间")
    semaphore = asyncio.Semaphore(max_parallel)
    outcomes: list[InvocationOutcome | None] = [None] * len(calls)

    async def invoke_one(index: int, call: ScheduledCall) -> None:
        async with semaphore:
            await observer(
                ToolActivity("started", call.call_id, call.name, call.arguments)
            )
            try:
                invoked = await runtime.invoke(
                    context,
                    call.prepared,
                    artifact_call_id=call.call_id,
                    progress_observer=observer,
                    progress_call_id=call.call_id,
                    preflight_context=call.preflight_context,
                    execution_profile=call.execution_profile,
                )
            except ToolFailure as exc:
                await observer(
                    ToolActivity(
                        "failed",
                        call.call_id,
                        call.name,
                        call.arguments,
                        error=str(exc),
                        error_code=exc.code,
                    )
                )
                outcomes[index] = InvocationOutcome(failure=exc)
            except Exception as exc:
                await observer(
                    ToolActivity(
                        "failed",
                        call.call_id,
                        call.name,
                        call.arguments,
                        error=str(exc),
                    )
                )
                raise
            else:
                outcomes[index] = InvocationOutcome(invoked=invoked)

    tasks = [
        asyncio.create_task(invoke_one(index, call))
        for index, call in enumerate(calls)
    ]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    if any(item is None for item in outcomes):
        raise RuntimeError("工具调度器未生成完整结果")
    return [item for item in outcomes if item is not None]
