from __future__ import annotations

import json
import subprocess
import time
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from benchmarks.agent_runtime.scoring import (
    case_result,
    error_codes,
    validate_cross_session,
    validate_locator,
    validate_parallel_edit,
    validate_shell_reads,
    validate_shell_writes,
    validate_stale,
    validate_web,
)
from benchmarks.agent_runtime.spec import (
    REMOTE_CONTEXT_WINDOW,
    REMOTE_MODEL,
    REMOTE_PROVIDER,
    TASKS,
    TaskSpec,
    shell_read_task,
    shell_write_task,
)
from benchmarks.agent_runtime.workspace import workspace_hashes
from benchmarks.tool_runtime.server import BenchmarkServer


TERMINAL = {"succeeded", "failed", "canceled"}


class AgentRuntimeBenchmark:
    def __init__(self, root: Path, repository_root: Path, workspace: Path) -> None:
        self.root = root
        self.repository_root = repository_root
        self.workspace = workspace
        self.evidence: dict[str, object] = {}
        self.ids: dict[str, object] = {}

    @staticmethod
    def _wait(api, run_id: str) -> tuple[dict, list[dict]]:
        from acceptance.api import approve_internal_opaque

        return api.wait_run(run_id, approval_handler=approve_internal_opaque)

    @staticmethod
    def _patch_conversation(api, conversation_id: str, **changes) -> dict:
        return api.json("PATCH", f"/conversations/{conversation_id}", json=changes)

    def _conversation(self, api, project_id: str, profile_id: str, task: TaskSpec) -> dict:
        return api.create_conversation(
            project_id,
            profile_id,
            task.title,
            agent_mode=task.agent_mode,
            permission_mode=task.permission_mode,
        )

    def _execute_task(
        self,
        api,
        project_id: str,
        profile_id: str,
        task: TaskSpec,
        *,
        conversation: dict | None = None,
    ) -> tuple[dict, list[dict], dict]:
        conversation = conversation or self._conversation(api, project_id, profile_id, task)
        started = api.start_run(
            conversation["id"],
            task.prompt,
            agent_mode=task.agent_mode,
            permission_mode=task.permission_mode,
        )
        run, events = self._wait(api, started["id"])
        return run, events, conversation

    @staticmethod
    def _configure_network(api, project_id: str, *, enabled: bool) -> dict:
        current = api.json("GET", f"/projects/{project_id}/network")
        return api.json(
            "PUT",
            f"/projects/{project_id}/network",
            json={
                "enabled": enabled,
                "search_enabled": enabled,
                "fetch_enabled": enabled,
                "search_provider": "tavily",
                "search_mode": "balanced",
                "safe_search": "moderate",
                "blocked_domains": [],
                "expected_sha256": current["sha256"],
            },
        )

    @staticmethod
    def _require_web(api) -> dict:
        provider = next(
            item
            for item in api.json("GET", "/network/providers")
            if item["provider"] == "tavily"
        )
        if not provider["enabled"] or not provider["configured"]:
            raise RuntimeError("Tavily 必须启用并配置真实 API Key")
        tested = api.json("POST", "/network/providers/tavily/test")
        if not tested["ok"] or tested["result_count"] < 1:
            raise RuntimeError("Tavily 真实连通性测试失败")
        return tested

    @staticmethod
    def _wait_with_stale_injection(
        api,
        run_id: str,
        workspace: Path,
    ) -> tuple[dict, list[dict]]:
        deadline = time.monotonic() + 900
        injected = False
        while time.monotonic() < deadline:
            events = api.json("GET", f"/runs/{run_id}/events")
            if not injected and any(
                event["event_type"] == "tool_finished"
                and (event.get("tool") or {}).get("tool_name") == "read_file"
                for event in events
            ):
                (workspace / "stale.txt").write_text(
                    "mode=external\nrevision=2\n",
                    encoding="utf-8",
                    newline="\n",
                )
                injected = True
            run = api.json("GET", f"/runs/{run_id}")
            if run["status"] in TERMINAL:
                return run, events
            time.sleep(0.05)
        raise TimeoutError("stale-sha 任务超时")

    @staticmethod
    def _sample_run_capacity(api, run_ids: list[str]) -> tuple[int, bool]:
        deadline = time.monotonic() + 120
        peak = 0
        fifth_queued = False
        while time.monotonic() < deadline:
            snapshots = [api.json("GET", f"/runs/{run_id}") for run_id in run_ids]
            active = sum(item["status"] in {"running", "awaiting_approval", "canceling"} for item in snapshots)
            peak = max(peak, active)
            fifth_queued = fifth_queued or (
                active == 4 and snapshots[4]["status"] == "queued"
            )
            if fifth_queued:
                return peak, True
            if all(item["status"] in TERMINAL for item in snapshots):
                return peak, False
            time.sleep(0.05)
        raise TimeoutError("Run Supervisor 容量采样超时")

    @staticmethod
    def _prefix_evidence(run_ids: list[str]) -> dict:
        from app.features.chat.context.models import ModelCallUsage
        from app.persistence.database import SessionLocal

        with SessionLocal() as session:
            rows = list(
                session.scalars(
                    select(ModelCallUsage)
                    .where(
                        ModelCallUsage.run_id.in_(run_ids),
                        ModelCallUsage.call_index == 1,
                    )
                    .order_by(ModelCallUsage.created_at)
                )
            )
        by_run = {row.run_id: row for row in rows}
        missing = [run_id for run_id in run_ids if run_id not in by_run]
        hashes = {run_id: by_run[run_id].prefix_hash for run_id in run_ids if run_id in by_run}
        cold = {
            run_id: by_run[run_id].cold_start_reason
            for run_id in run_ids
            if run_id in by_run
        }
        return {
            "missing": missing,
            "hashes": hashes,
            "cold_start_reasons": cold,
        }

    def execute(self) -> dict:
        with ExitStack() as stack:
            server = stack.enter_context(
                BenchmarkServer(
                    self.root,
                    self.repository_root,
                    environment={
                        "RAG_CHAT_RUN_PARALLELISM": "4",
                        "RAG_CHAT_TOOL_PARALLELISM": "4",
                        "RAG_LOCAL_INFERENCE_PARALLELISM": "1",
                        "RAG_SHELL_PROCESS_PARALLELISM": "4",
                    },
                )
            )
            from acceptance.api import AcceptanceApi

            api = AcceptanceApi(server.api_root)
            stack.callback(api.close)
            remote = api.clone_remote_profile(
                provider=REMOTE_PROVIDER,
                model=REMOTE_MODEL,
                context_window=REMOTE_CONTEXT_WINDOW,
                name=f"Agent Runtime {self.root.name[-8:]}",
            )
            web_test = self._require_web(api)
            project = api.create_project(self.workspace, self.root.name)
            self._configure_network(api, project["id"], enabled=True)
            self.ids.update(project=project["id"], remote_profile=remote["id"])

            locator_run, locator_events, lineage = self._execute_task(
                api, project["id"], remote["id"], TASKS["local_locator"]
            )
            web_run, web_events, _ = self._execute_task(
                api, project["id"], remote["id"], TASKS["web_current"]
            )

            self._patch_conversation(api, lineage["id"], agent_mode="plan")
            before_plan = workspace_hashes(self.workspace)
            plan_run, plan_events, _ = self._execute_task(
                api,
                project["id"],
                remote["id"],
                TASKS["plan"],
                conversation=lineage,
            )
            after_plan = workspace_hashes(self.workspace)
            plan_changes = api.json("GET", f"/runs/{plan_run['id']}/workspace-changes")

            self._configure_network(api, project["id"], enabled=False)
            self._patch_conversation(
                api,
                lineage["id"],
                agent_mode="default",
                permission_mode="ask",
            )
            lineage_run, lineage_events, _ = self._execute_task(
                api,
                project["id"],
                remote["id"],
                TASKS["lineage"],
                conversation=lineage,
            )

            edit_run, edit_events, _ = self._execute_task(
                api, project["id"], remote["id"], TASKS["parallel_edit"]
            )
            edit_changes = api.json("GET", f"/runs/{edit_run['id']}/workspace-changes")

            stale_conversation = self._conversation(
                api, project["id"], remote["id"], TASKS["stale_sha"]
            )
            stale_started = api.start_run(
                stale_conversation["id"],
                TASKS["stale_sha"].prompt,
            )
            stale_run, stale_events = self._wait_with_stale_injection(
                api,
                stale_started["id"],
                self.workspace,
            )

            shared = [
                self._conversation(api, project["id"], remote["id"], TASKS[key])
                for key in ("shared_a", "shared_b")
            ]
            shared_started = [
                api.start_run(conversation["id"], TASKS[key].prompt)
                for conversation, key in zip(shared, ("shared_a", "shared_b"), strict=True)
            ]
            shared_cases = [self._wait(api, run["id"]) for run in shared_started]

            shell_specs = [shell_read_task(index) for index in range(1, 6)]
            shell_conversations = [
                self._conversation(api, project["id"], remote["id"], task)
                for task in shell_specs
            ]
            shell_started = [
                api.start_run(conversation["id"], task.prompt)
                for conversation, task in zip(shell_conversations, shell_specs, strict=True)
            ]
            supervisor_peak, fifth_queued = self._sample_run_capacity(
                api, [run["id"] for run in shell_started]
            )
            shell_cases = [self._wait(api, run["id"]) for run in shell_started]
            shell_version = subprocess.run(
                [
                    "pwsh",
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "$PSVersionTable.PSVersion.ToString()",
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()

            write_specs = [shell_write_task(index) for index in (1, 2)]
            write_conversations = [
                self._conversation(api, project["id"], remote["id"], task)
                for task in write_specs
            ]
            write_started = [
                api.start_run(
                    conversation["id"],
                    task.prompt,
                    permission_mode=task.permission_mode,
                )
                for conversation, task in zip(
                    write_conversations, write_specs, strict=True
                )
            ]
            write_cases = [self._wait(api, run["id"]) for run in write_started]

            lineage_ids = [
                locator_run["id"],
                plan_run["id"],
                lineage_run["id"],
                web_run["id"],
            ]
            prefix = self._prefix_evidence(lineage_ids)
            schema_hashes = {
                run["id"]: run["tool_schema_hash"]
                for run in (
                    locator_run,
                    plan_run,
                    lineage_run,
                    web_run,
                )
            }
            dynamic_runs = [locator_run, plan_run, lineage_run, web_run]
            stable_checks = {
                "all_first_calls_recorded": not prefix["missing"],
                "stable_prefix_hash_equal": len(set(prefix["hashes"].values())) == 1,
                "tool_schema_hash_equal": len(set(schema_hashes.values())) == 1,
                "protocol_v3": all(run["tool_protocol_version"] == 3 for run in dynamic_runs),
                "plan_snapshot": plan_run["agent_mode"] == "plan",
                "default_snapshots": all(
                    run["agent_mode"] == "default"
                    for run in (locator_run, lineage_run, web_run)
                ),
                "no_lineage_prefix_reset": prefix["cold_start_reasons"].get(plan_run["id"])
                != "stable_prefix_changed"
                and prefix["cold_start_reasons"].get(lineage_run["id"])
                != "stable_prefix_changed",
            }

            results = {
                "local_locator": validate_locator(locator_run, locator_events),
                "web_current": validate_web(web_run, web_events),
                "plan": case_result(
                    {
                        "run_succeeded": plan_run["status"] == "succeeded",
                        "mode_snapshot_plan": plan_run["agent_mode"] == "plan",
                        "workspace_unchanged": before_plan == after_plan,
                        "zero_audited_changes": not plan_changes["changes"],
                        "no_mutating_tools": not {
                            "edit_file",
                            "install_skill",
                            "run_skill_script",
                            "task_cancel",
                        }
                        & set(
                            event["tool"]["tool_name"]
                            for event in plan_events
                            if event.get("tool")
                        ),
                        "no_tool_errors": not error_codes(plan_events),
                    },
                    tool_names=[
                        event["tool"]["tool_name"]
                        for event in plan_events
                        if event.get("tool")
                        and event["event_type"] == "tool_finished"
                    ],
                ),
                "parallel_edit": validate_parallel_edit(
                    self.workspace, edit_run, edit_events, edit_changes
                ),
                "stale_sha": validate_stale(
                    self.workspace, stale_run, stale_events
                ),
                "cross_session": validate_cross_session(
                    self.workspace, shared_cases
                ),
                "shell_reads_and_runs": validate_shell_reads(
                    shell_cases,
                    supervisor_peak,
                    fifth_queued,
                    shell_version,
                ),
                "shell_writes": validate_shell_writes(
                    self.workspace, write_cases
                ),
                "stable_prefix": case_result(
                    stable_checks,
                    prefix=prefix,
                    schema_hashes=schema_hashes,
                ),
            }
            self.evidence = {
                "web_provider_test": web_test,
                "runs": {
                    "locator": {"run": locator_run, "events": locator_events},
                    "web": {"run": web_run, "events": web_events},
                    "plan": {"run": plan_run, "events": plan_events},
                    "lineage": {"run": lineage_run, "events": lineage_events},
                    "edit": {"run": edit_run, "events": edit_events, "changes": edit_changes},
                    "stale": {"run": stale_run, "events": stale_events},
                    "shared": [
                        {"run": run, "events": events} for run, events in shared_cases
                    ],
                    "shell_reads": [
                        {"run": run, "events": events} for run, events in shell_cases
                    ],
                    "shell_writes": [
                        {"run": run, "events": events} for run, events in write_cases
                    ],
                },
            }
            return {
                "schema_version": 1,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "run_id": self.root.name,
                "profile": {
                    "provider": remote["provider"],
                    "model": remote["model"],
                },
                "configuration": {
                    "run_parallelism": 4,
                    "tool_parallelism": 4,
                    "local_inference_parallelism": 1,
                    "shell_process_parallelism": 4,
                },
                "ids": self.ids,
                "results": results,
                "passed": all(item["passed"] for item in results.values()),
            }

    def write_outputs(self, report: dict) -> Path:
        report_path = self.root / "report.json"
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
            newline="\n",
        )
        (self.root / "api-evidence.json").write_text(
            json.dumps(self.evidence, ensure_ascii=False, indent=2),
            encoding="utf-8",
            newline="\n",
        )
        return report_path
