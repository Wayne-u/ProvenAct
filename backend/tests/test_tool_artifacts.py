import json
from uuid import uuid4

from app.core.config import get_settings
from app.runtime.tool_artifacts import (
    delete_run_artifacts,
    persist_large_tool_output,
    project_tool_output,
)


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
        stored = get_settings().data_dir / artifact_path
        assert stored.is_file()
        assert json.loads(stored.read_text(encoding="utf-8")) == payload
        projection = json.loads(
            project_tool_output(
                payload,
                kind="read",
                summary="读取大文件",
                artifact_path=artifact_path,
                max_tokens=2_000,
            )
        )
        assert projection["artifact_path"] == artifact_path
        assert projection["text_head"].startswith("start-marker")
        assert projection["text_tail"].endswith("end-marker")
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
    assert not (get_settings().artifact_dir / "runs" / run_id).exists()


def test_execute_write_and_evidence_projections_expose_only_relevant_fields():
    execute = json.loads(
        project_tool_output(
            {
                "command": "pytest",
                "exit_code": 1,
                "stdout": "output",
                "stderr": "failure",
                "unrelated": "hidden",
            },
            kind="execute",
            summary="执行失败",
            artifact_path="artifacts/runs/run/tools/call.json",
            max_tokens=500,
        )
    )
    write = json.loads(
        project_tool_output(
            {"target": "app.py", "bytes": 120, "status": "succeeded", "text": "hidden"},
            kind="write",
            summary="写入完成",
            artifact_path="",
            max_tokens=500,
        )
    )
    evidence = json.loads(
        project_tool_output(
            {
                "query": "上下文",
                "evidence": [{"evidence_id": "E1", "excerpt": "关键证据"}],
                "text": "hidden",
            },
            kind="evidence",
            summary="检索完成",
            artifact_path="",
            max_tokens=500,
        )
    )

    assert execute["exit_code"] == 1
    assert execute["stderr_head"] == "failure"
    assert "unrelated" not in execute
    assert write == {
        "kind": "write",
        "summary": "写入完成",
        "target": "app.py",
        "bytes": 120,
        "status": "succeeded",
    }
    assert evidence["evidence"][0]["evidence_id"] == "E1"
    assert "text" not in evidence
