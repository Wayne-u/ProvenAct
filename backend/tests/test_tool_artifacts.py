import json
from uuid import uuid4

import pytest
from pydantic import BaseModel

from app.core.config import get_settings
from app.runtime.tools.artifacts import (
    delete_run_artifacts,
    persist_large_tool_output,
    render_tool_payload,
    resolve_artifact,
)
from app.runtime.tools.contracts import ToolContext, ToolRegistry, ToolResult, ToolSpec
from app.runtime.tools.projection import project_tool_result, result_token_budget
from app.runtime.tools.runtime import ToolRuntime


class EmptyInput(BaseModel):
    pass


def _fields(_value: BaseModel):
    return []


def test_large_tool_output_is_persisted_and_read_projection_keeps_edges():
    run_id = f"artifact-{uuid4()}"
    payload = {
        "path": "docs/large.txt",
        "text": "start-marker" + ("正文" * 6_000) + "end-marker",
    }
    try:
        artifact_path = persist_large_tool_output(
            run_id,
            "call/unsafe",
            payload,
            threshold_tokens=100,
        )
        stored = resolve_artifact(artifact_path)
        assert stored.is_file()
        assert json.loads(stored.read_text(encoding="utf-8")) == payload
        projection = json.loads(
            render_tool_payload(
                {"path": payload["path"], "text": payload["text"]},
                summary="读取大文件",
                artifact_path=artifact_path,
                max_tokens=2_000,
            )
        )
        assert projection["artifact_path"] == artifact_path
        assert projection["trust"] == "untrusted"
        assert projection["text"].startswith("start-marker")
        assert projection["truncated"] is True
    finally:
        delete_run_artifacts([run_id])


def test_small_output_stays_inline_without_artifact():
    run_id = f"artifact-{uuid4()}"
    artifact_path = persist_large_tool_output(
        run_id,
        "call-1",
        {"value": "small"},
        threshold_tokens=100,
    )

    assert artifact_path == ""
    assert not (get_settings().run_artifact_dir / run_id).exists()


def test_renderer_only_exposes_the_payload_selected_by_the_tool():
    execute = json.loads(
        render_tool_payload(
            {
                "command": "pytest",
                "exit_code": 1,
                "stdout_tail": "output",
            },
            summary="执行失败",
            artifact_path="artifacts/runs/run/tools/call.json",
            max_tokens=500,
        )
    )
    write = json.loads(
        render_tool_payload(
            {"target": "app.py", "bytes": 120, "status": "succeeded"},
            summary="写入完成",
            artifact_path="",
            max_tokens=500,
        )
    )
    evidence = json.loads(
        render_tool_payload(
            {
                "query": "上下文",
                "evidence": [{"evidence_id": "E1", "excerpt": "关键证据"}],
            },
            summary="检索完成",
            artifact_path="",
            max_tokens=500,
        )
    )

    assert execute["exit_code"] == 1
    assert execute["stdout_tail"] == "output"
    assert write == {
        "summary": "写入完成",
        "target": "app.py",
        "bytes": 120,
        "status": "succeeded",
        "trust": "untrusted",
    }
    assert evidence["evidence"][0]["evidence_id"] == "E1"
    assert evidence["summary"] == "检索完成"


def test_result_budget_applies_single_and_batch_limits_before_first_exposure():
    assert (
        result_token_budget(
            active_tool_tokens=0,
            assistant_message={"role": "assistant", "tool_calls": []},
            pending_messages=[],
            active_max_tokens=100_000,
            batch_max_tokens=48_000,
            single_max_tokens=12_000,
            remaining_slots=8,
        )
        == 6_000
    )


def test_read_projection_exposes_an_exact_continuation_line():
    projection = json.loads(
        render_tool_payload(
            {
                "path": "src/large.cpp",
                "start_line": 10,
                "end_line": 109,
                "content": "".join(f"line-{index} {'x' * 100}\n" for index in range(100)),
            },
            summary="读取大文件",
            artifact_path="artifacts/runs/run/tools/read.json",
            max_tokens=300,
        )
    )

    assert projection["content"].endswith("\n")
    assert projection["content_truncated"] is True
    assert 10 <= projection["projected_end_line"] < 109
    assert projection["next_start_line"] == projection["projected_end_line"] + 1


@pytest.mark.asyncio
async def test_runtime_persists_full_data_instead_of_model_projection():
    persisted = []

    async def handler(_context, _value):
        return ToolResult(
            {"full": "complete result"},
            "done",
            model_payload={"visible": "projection"},
        )

    def write(_run_id, _call_id, payload, _threshold_tokens):
        persisted.append(payload)
        return "artifacts/result.json"

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("sample", "Sample", "", EmptyInput, handler, _fields)]),
        artifact_writer=write,
    )
    prepared = runtime.prepare("sample", {})
    invoked = await runtime.invoke(
        ToolContext("run"),
        prepared,
        artifact_call_id="call",
    )

    assert persisted == [{"full": "complete result"}]
    assert invoked.result.visible_payload() == {"visible": "projection"}


@pytest.mark.asyncio
async def test_artifact_write_failure_fails_the_tool_invocation():
    async def handler(_context, _value):
        return ToolResult({"full": "large result"}, "done")

    def fail_write(_run_id, _call_id, _payload, _threshold_tokens):
        raise OSError("artifact storage failed")

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("sample", "Sample", "", EmptyInput, handler, _fields)]),
        artifact_writer=fail_write,
    )
    with pytest.raises(OSError, match="artifact storage failed"):
        await runtime.invoke(
            ToolContext("run"),
            runtime.prepare("sample", {}),
            artifact_call_id="call",
        )


@pytest.mark.asyncio
async def test_first_exposure_overflow_persists_artifact_and_freezes_projection():
    writes = []
    full_content = "marker\n" + (("x" * 100) + "\n") * 100

    async def handler(_context, _value):
        return ToolResult({"content": full_content}, "large result")

    def write(_run_id, _call_id, payload, threshold_tokens):
        if threshold_tokens is None:
            return ""
        writes.append((payload, threshold_tokens))
        return "runs/run/tools/call.json"

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("sample", "Sample", "", EmptyInput, handler, _fields)]),
        artifact_writer=write,
    )
    context = ToolContext("run")
    invoked = await runtime.invoke(
        context,
        runtime.prepare("sample", {}),
        artifact_call_id="call",
    )

    first = project_tool_result(
        runtime,
        context,
        invoked,
        call_id="call",
        max_tokens=500,
        artifact_preview_chars=2_000,
    )
    second = project_tool_result(
        runtime,
        context,
        invoked,
        call_id="call",
        max_tokens=500,
        artifact_preview_chars=2_000,
    )

    projected = json.loads(first)
    assert writes == [({"content": full_content}, 0)]
    assert projected["artifact_path"] == "runs/run/tools/call.json"
    assert projected["execution_id"]
    assert projected["continuation"] == {
        "tool": "read_tool_output",
        "arguments": {
            "execution_id": projected["execution_id"],
            "offset": 0,
            "max_chars": get_settings().agent_tool_output_page_chars,
        },
    }
    assert len(projected["content"]) <= 2_000
    assert projected["content_truncated"] is True
    assert first == second


@pytest.mark.asyncio
async def test_binary_artifact_does_not_offer_text_continuation():
    async def handler(_context, _value):
        return ToolResult(
            {"mime_type": "application/pdf"},
            "PDF 已保存",
            artifact_path="runs/run/tools/call.pdf",
            artifact_media_type="application/pdf",
        )

    runtime = ToolRuntime(
        ToolRegistry([ToolSpec("sample", "Sample", "", EmptyInput, handler, _fields)])
    )
    context = ToolContext("run")
    invoked = await runtime.invoke(
        context,
        runtime.prepare("sample", {}),
        artifact_call_id="call",
    )

    projected = json.loads(
        project_tool_result(
            runtime,
            context,
            invoked,
            call_id="call",
            max_tokens=500,
            artifact_preview_chars=2_000,
        )
    )

    assert projected["execution_id"]
    assert "continuation" not in projected
