import json
from uuid import uuid4

import pytest
from pydantic import BaseModel

from app.core.config import get_settings
from app.runtime.tools.contracts import (
    ToolContext,
    ToolRegistry,
    ToolResult,
    ToolSpec,
)
from app.runtime.tools.artifacts import artifact_writer, delete_run_artifacts
from app.runtime.tools.errors import ToolFailure
from app.runtime.tools.execution_profile import serial_profile
from app.runtime.tools.loop import run_tool_loop
from app.runtime.tools.runtime import ToolRuntime
from app.runtime.tools.state import ToolLoopState


class MemoInput(BaseModel):
    value: str


class RangeInput(BaseModel):
    start: int
    end: int


def tool_call(call_id: str, name: str, value: str) -> dict:
    return {
        "id": call_id,
        "function": {
            "name": name,
            "arguments": json.dumps({"value": value}),
        },
    }


def tool_context(run_id: str) -> ToolContext:
    return ToolContext(run_id)


@pytest.mark.asyncio
async def test_run_read_cache_hit_does_not_consume_tool_budget():
    invocations = 0

    async def read(_context, value):
        nonlocal invocations
        invocations += 1
        return ToolResult(
            {"value": value.value},
            "读取完成",
            model_usages=[
                {
                    "input_tokens": 30,
                    "output_tokens": 2,
                    "cached_input_tokens": 10,
                }
            ],
        )

    registry = ToolRegistry(
        [
            ToolSpec(
                "read",
                "读取",
                "读取数据",
                MemoInput,
                read,
                lambda _value: [],
                cache_scope="run",
            )
        ]
    )

    class Client:
        decisions = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.decisions += 1
            if self.decisions <= 2:
                return {
                    "content": "",
                    "tool_calls": [tool_call(f"call-{self.decisions}", "read", "same")],
                }, {}
            return {"content": "完成", "tool_calls": []}, {}

    activities = []

    async def observe(activity):
        activities.append(activity)

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "重复读取"}]),
        ToolRuntime(registry),
        tool_context("memo-run"),
        max_rounds=3,
        max_tool_calls=2,
        max_output_tokens=1_000,
        max_tool_result_tokens=1_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    finished = [activity for activity in activities if activity.phase == "finished"]
    assert invocations == 1
    assert result.tool_calls_used == 1
    assert [activity.cached for activity in finished] == [False, True]
    assert result.model_calls == 4
    assert result.input_tokens == 30
    assert result.cached_input_tokens == 10
    assert result.peak_input_tokens == 30


@pytest.mark.asyncio
async def test_run_cache_can_project_a_covered_request():
    invocations = 0

    async def read(_context, value):
        nonlocal invocations
        invocations += 1
        return ToolResult(
            {"start": value.start, "end": value.end},
            "读取完成",
        )

    def project(cached, invoked, requested):
        if cached.start > requested.start or cached.end < requested.end:
            return None
        invoked.result.data = {"start": requested.start, "end": requested.end}
        return invoked

    registry = ToolRegistry([
        ToolSpec(
            "range",
            "范围读取",
            "读取范围",
            RangeInput,
            read,
            lambda _value: [],
            cache_scope="run",
            cache_resolver=project,
        )
    ])

    class Client:
        decisions = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.decisions += 1
            if self.decisions == 1:
                arguments = {"start": 1, "end": 100}
            elif self.decisions == 2:
                arguments = {"start": 20, "end": 30}
            else:
                return {"content": "完成", "tool_calls": []}, {}
            return {
                "content": "",
                "tool_calls": [{
                    "id": f"call-{self.decisions}",
                    "function": {
                        "name": "range",
                        "arguments": json.dumps(arguments),
                    },
                }],
            }, {}

    cached = []
    snapshots = []

    async def observe(activity):
        if activity.phase == "finished":
            cached.append(activity.cached)

    async def observe_state(state, current_tokens):
        snapshots.append((state.tool_calls_used, current_tokens))

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "读取子范围"}]),
        ToolRuntime(registry),
        tool_context("range-cache-run"),
        max_rounds=3,
        max_tool_calls=2,
        max_output_tokens=1_000,
        max_tool_result_tokens=2_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
        state_observer=observe_state,
    )

    assert result.stop_reason == "completed"
    assert invocations == 1
    assert cached == [False, True]
    assert len(snapshots) == 2
    assert all(current_tokens > 0 for _used, current_tokens in snapshots)


@pytest.mark.asyncio
async def test_write_invalidates_run_read_cache_before_same_group_read():
    read_invocations = 0
    write_invocations = 0

    async def read(_context, value):
        nonlocal read_invocations
        read_invocations += 1
        return ToolResult({"value": value.value}, "读取完成")

    async def write(_context, value):
        nonlocal write_invocations
        write_invocations += 1
        return ToolResult({"value": value.value}, "写入完成")

    registry = ToolRegistry(
        [
            ToolSpec(
                "read",
                "读取",
                "读取数据",
                MemoInput,
                read,
                lambda _value: [],
                cache_scope="run",
            ),
            ToolSpec(
                "write",
                "写入",
                "写入数据",
                MemoInput,
                write,
                lambda _value: [],
                execution=serial_profile(effect="mutating"),
                result_kind="file_change",
            ),
        ]
    )
    rounds = [
        [tool_call("call-1", "read", "same")],
        [tool_call("call-2", "read", "same")],
        [
            tool_call("call-3", "write", "change"),
            tool_call("call-4", "read", "same"),
        ],
    ]

    class Client:
        decisions = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            if self.decisions < len(rounds):
                calls = rounds[self.decisions]
                self.decisions += 1
                return {"content": "", "tool_calls": calls}, {}
            return {"content": "完成", "tool_calls": []}, {}

    cached = []

    async def observe(activity):
        if activity.phase == "finished":
            cached.append(activity.cached)

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "读写后再读"}]),
        ToolRuntime(registry),
        tool_context("invalidate-run"),
        max_rounds=4,
        max_tool_calls=4,
        max_output_tokens=1_000,
        max_tool_result_tokens=2_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert read_invocations == 2
    assert write_invocations == 1
    assert result.tool_calls_used == 3
    assert cached == [False, True, False, False]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("changed_path", "expected_read_invocations"),
    [("other.txt", 1), ("target.txt", 2)],
)
async def test_workspace_change_only_invalidates_dependent_read_cache(
    changed_path: str,
    expected_read_invocations: int,
):
    read_invocations = 0

    async def read(_context, value):
        nonlocal read_invocations
        read_invocations += 1
        return ToolResult(
            {"value": value.value},
            "读取完成",
            cache_paths=("target.txt",),
        )

    async def write(_context, value):
        return ToolResult(
            {"value": value.value},
            "写入完成",
            workspace_changes=(changed_path,),
        )

    registry = ToolRegistry(
        [
            ToolSpec(
                "read",
                "读取",
                "读取数据",
                MemoInput,
                read,
                lambda _value: [],
                cache_scope="run",
            ),
            ToolSpec(
                "write",
                "写入",
                "写入数据",
                MemoInput,
                write,
                lambda _value: [],
                execution=serial_profile(effect="mutating"),
            ),
        ]
    )
    rounds = [
        [tool_call("read-1", "read", "same")],
        [
            tool_call("write", "write", "change"),
            tool_call("read-2", "read", "same"),
        ],
    ]

    class Client:
        index = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            if self.index < len(rounds):
                calls = rounds[self.index]
                self.index += 1
                return {"content": "", "tool_calls": calls}, {}
            return {"content": "完成", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "按路径失效缓存"}]),
        ToolRuntime(registry),
        tool_context("path-cache-run"),
        max_rounds=3,
        max_tool_calls=4,
        max_output_tokens=1_000,
        max_tool_result_tokens=2_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert result.stop_reason == "completed"
    assert read_invocations == expected_read_invocations


@pytest.mark.asyncio
async def test_resource_change_failure_invalidates_dependent_read_cache():
    read_invocations = 0

    async def read(_context, _value):
        nonlocal read_invocations
        read_invocations += 1
        return ToolResult(
            {"value": read_invocations},
            "读取完成",
            cache_paths=("target.txt",),
        )

    async def stale_write(_context, _value):
        raise ToolFailure(
            "文件版本已变化",
            code="RESOURCE_CHANGED",
            details={"changed_paths": ["target.txt"]},
        )

    registry = ToolRegistry(
        [
            ToolSpec(
                "read",
                "读取",
                "读取数据",
                MemoInput,
                read,
                lambda _value: [],
                cache_scope="run",
            ),
            ToolSpec(
                "write",
                "写入",
                "写入数据",
                MemoInput,
                stale_write,
                lambda _value: [],
                execution=serial_profile(effect="mutating"),
            ),
        ]
    )
    rounds = [
        [tool_call("read-1", "read", "same")],
        [tool_call("write-1", "write", "change")],
        [tool_call("read-2", "read", "same")],
    ]

    class Client:
        index = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            if self.index < len(rounds):
                calls = rounds[self.index]
                self.index += 1
                return {"content": "", "tool_calls": calls}, {}
            return {"content": "完成", "tool_calls": []}, {}

    async def observe(_activity):
        return None

    result = await run_tool_loop(
        Client(),
        ToolLoopState([{"role": "user", "content": "处理外部文件变更"}]),
        ToolRuntime(registry),
        tool_context("resource-change-run"),
        max_rounds=4,
        max_tool_calls=4,
        max_output_tokens=1_000,
        max_tool_result_tokens=2_000,
        max_context_tokens=100_000,
        thinking_effort="off",
        observer=observe,
    )

    assert result.stop_reason == "completed"
    assert read_invocations == 2


@pytest.mark.asyncio
async def test_cache_hit_reuses_the_original_large_output_artifact():
    run_id = f"memo-artifact-{uuid4()}"
    invocations = 0

    async def read(_context, value):
        nonlocal invocations
        invocations += 1
        return ToolResult(
            {"value": value.value, "text": "large-output" * 5_000},
            "读取大结果",
        )

    registry = ToolRegistry(
        [
            ToolSpec(
                "read",
                "读取",
                "读取数据",
                MemoInput,
                read,
                lambda _value: [],
                cache_scope="run",
            )
        ]
    )

    class Client:
        decisions = 0

        async def tool_decision_with_usage(self, *_args, **_kwargs):
            self.decisions += 1
            if self.decisions <= 2:
                return {
                    "content": "",
                    "tool_calls": [tool_call(f"call-{self.decisions}", "read", "same")],
                }, {}
            return {"content": "完成", "tool_calls": []}, {}

    artifact_paths = []

    async def observe(activity):
        if activity.phase == "finished":
            artifact_paths.append(activity.invoked.result.artifact_path)

    try:
        await run_tool_loop(
            Client(),
            ToolLoopState([{"role": "user", "content": "重复读取大结果"}]),
            ToolRuntime(
                registry,
                artifact_writer=artifact_writer(
                    get_settings().agent_tool_result_max_tokens
                ),
            ),
            tool_context(run_id),
            max_rounds=3,
                max_tool_calls=2,
            max_output_tokens=1_000,
            max_tool_result_tokens=10_000,
            max_context_tokens=100_000,
            thinking_effort="off",
            observer=observe,
        )

        artifact_files = list(
            (get_settings().run_artifact_dir / run_id / "tools").glob("*.json")
        )
        assert invocations == 1
        assert artifact_paths[0] == artifact_paths[1]
        assert len(artifact_files) == 1
    finally:
        delete_run_artifacts([run_id])
