from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from benchmarks.tool_runtime.server import BenchmarkServer  # noqa: E402
from benchmarks.tool_runtime.spec import (  # noqa: E402
    CONFLICT_PROMPT,
    MODEL_CONTEXT_WINDOW,
    MODEL_NAME,
    MODEL_PROVIDER,
    NORMAL_PROMPT,
    THINKING_EFFORT,
    new_run_id,
    run_root,
)
from benchmarks.tool_runtime.validation import (  # noqa: E402
    validate_conflict,
    validate_normal,
    write_report,
)
from benchmarks.tool_runtime.workspace import prepare_workspaces  # noqa: E402


def _wait_with_conflict(api, run_id: str, workspace: Path) -> tuple[dict, list[dict]]:
    deadline = time.monotonic() + 900
    injected = False
    while time.monotonic() < deadline:
        events = api.json("GET", f"/runs/{run_id}/events")
        if not injected and any(
            event["event_type"] == "tool_finished"
            and (event.get("tool") or {}).get("tool_name") == "read_file"
            for event in events
        ):
            (workspace / "config.txt").write_text(
                "mode=external\nrevision=2\n",
                encoding="utf-8",
                newline="\n",
            )
            injected = True
        run = api.json("GET", f"/runs/{run_id}")
        if run["status"] in {"succeeded", "failed", "canceled"}:
            return run, events
        time.sleep(0.1)
    raise TimeoutError("冲突样本超时")


def execute(base_path: str | None = None) -> Path:
    run_id = new_run_id()
    root = run_root(run_id, base_path)
    root.mkdir(parents=True)
    workspaces = prepare_workspaces(root, Path(__file__).parent / "fixtures")
    with BenchmarkServer(root, ROOT) as server:
        from acceptance.api import AcceptanceApi, approve_internal_opaque

        api = AcceptanceApi(server.api_root)
        try:
            profile = api.clone_remote_profile(
                provider=MODEL_PROVIDER,
                model=MODEL_NAME,
                context_window=MODEL_CONTEXT_WINDOW,
                name=f"Tool Runtime benchmark {run_id[-8:]}",
            )
            normal_project = api.create_project(workspaces["normal"], f"{run_id} normal")
            normal_chat = api.create_conversation(
                normal_project["id"],
                profile["id"],
                "Tool runtime normal",
                thinking_effort=THINKING_EFFORT,
            )
            normal_started = api.start_run(
                normal_chat["id"],
                NORMAL_PROMPT,
                thinking_effort=THINKING_EFFORT,
            )
            normal_run, normal_events = api.wait_run(
                normal_started["id"],
                approval_handler=approve_internal_opaque,
            )
            tasks = api.json(
                "GET",
                f"/projects/{normal_project['id']}/tasks",
            )

            conflict_project = api.create_project(
                workspaces["conflict"],
                f"{run_id} conflict",
            )
            conflict_chat = api.create_conversation(
                conflict_project["id"],
                profile["id"],
                "Tool runtime conflict",
                thinking_effort=THINKING_EFFORT,
            )
            conflict_started = api.start_run(
                conflict_chat["id"],
                CONFLICT_PROMPT,
                thinking_effort=THINKING_EFFORT,
            )
            conflict_run, conflict_events = _wait_with_conflict(
                api,
                conflict_started["id"],
                workspaces["conflict"],
            )
            report = {
                "schema_version": 1,
                "run_id": run_id,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "api_root": server.api_root,
                "profile": {
                    "provider": profile["provider"],
                    "model": profile["model"],
                    "thinking_effort": THINKING_EFFORT,
                },
                "ids": {
                    "normal_project": normal_project["id"],
                    "normal_conversation": normal_chat["id"],
                    "normal_run": normal_run["id"],
                    "conflict_project": conflict_project["id"],
                    "conflict_conversation": conflict_chat["id"],
                    "conflict_run": conflict_run["id"],
                },
                "normal": validate_normal(
                    workspaces["normal"],
                    normal_run,
                    normal_events,
                    tasks,
                ),
                "conflict": validate_conflict(
                    workspaces["conflict"],
                    conflict_run,
                    conflict_events,
                ),
            }
            report["passed"] = report["normal"]["passed"] and report["conflict"]["passed"]
            report_path = root / "report.json"
            write_report(report_path, report)
            (root / "api-evidence.json").write_text(
                json.dumps(
                    {
                        "normal": {"run": normal_run, "events": normal_events, "tasks": tasks},
                        "conflict": {"run": conflict_run, "events": conflict_events},
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
                newline="\n",
            )
            return report_path
        finally:
            api.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--benchmark-base")
    args = parser.parse_args()
    report = execute(args.benchmark_base)
    print(report)
    return 0 if json.loads(report.read_text(encoding="utf-8"))["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
