from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import time
from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

from acceptance.context_environment import backup_database, wait_for_health

from .evidence import collect_conversation_evidence, save_evidence
from .spec import (
    BENCHMARK_THINKING_EFFORT,
    MODEL_CONTEXT_WINDOW,
    MODEL_NAME,
    MODEL_PROVIDER,
    PROVIDER_500_RETRY_LIMIT,
    SCHEMA_VERSION,
    SUITES,
    SuiteSpec,
)


TERMINAL = {"succeeded", "failed", "canceled"}
_PROVIDER_500 = re.compile(
    r"(?:error code:|status code:|http|status_code=)\s*500\b"
    r"|\b500 internal server error\b",
    re.IGNORECASE,
)


def benchmark_approval(approval: dict) -> str:
    risks = set(approval.get("risk_types") or [])
    targets = approval.get("targets") or []
    if risks == {"opaque_execution"} and not targets:
        return "once"
    return "reject"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _save(path: Path, value: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8",
        newline="\n",
    )
    temporary.replace(path)


def prepare_runtime(root: Path, repository_root: Path) -> dict[str, str]:
    from app.core.config import get_settings

    runtime = root / "runtime"
    runtime_data = runtime / "data"
    runtime_private = runtime / "private-state"
    database = runtime_data / "metadata.db"
    if not database.is_file():
        backup_database(repository_root / "data" / "metadata.db", database)
    source_skills = get_settings().user_skills_dir
    target_skills = runtime_private / "skills"
    target_skills.mkdir(parents=True, exist_ok=True)
    for spec in SUITES.values():
        source = source_skills / spec.skill
        target = target_skills / spec.skill
        if target.exists():
            continue
        if not (source / "SKILL.md").is_file():
            raise RuntimeError(f"缺少用户级 Skill：{spec.skill}")
        shutil.copytree(source, target)
    environment = {
        "DATA_DIR": str(runtime_data),
        "PRIVATE_STATE_DIR": str(runtime_private),
        "WORKSPACE_SNAPSHOT_DIR": str(runtime / "workspace-snapshots"),
        "ALLOWED_HOSTS": "localhost,127.0.0.1",
        "RAG_AUTO_START": "false",
        "AGENT_RUN_PARALLELISM": "4",
        "AGENT_TOOL_PARALLELISM": "4",
        "LOCAL_INFERENCE_PARALLELISM": "1",
        "SHELL_PROCESS_PARALLELISM": "4",
        "SHELL_DETACHED_PARALLELISM": "3",
        "SHELL_FOREGROUND_YIELD_SECONDS": "25",
    }
    os.environ.update(environment)
    get_settings.cache_clear()
    return environment


class BenchmarkServer:
    def __init__(self, root: Path, repository_root: Path) -> None:
        self.root = root
        self.repository_root = repository_root
        self.process: subprocess.Popen[str] | None = None
        self._stack = ExitStack()
        self.api_root = ""

    def __enter__(self):
        environment = os.environ.copy()
        environment.update(prepare_runtime(self.root, self.repository_root))
        port = _free_port()
        stdout = self._stack.enter_context(
            (self.root / "artifacts" / "backend.stdout.log").open(
                "a", encoding="utf-8"
            )
        )
        stderr = self._stack.enter_context(
            (self.root / "artifacts" / "backend.stderr.log").open(
                "a", encoding="utf-8"
            )
        )
        self.process = subprocess.Popen(
            [
                str(self.repository_root / ".venv" / "Scripts" / "python.exe"),
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=self.repository_root / "backend",
            env=environment,
            stdout=stdout,
            stderr=stderr,
            text=True,
        )
        self.api_root = f"http://127.0.0.1:{port}/api"
        wait_for_health(self.api_root, self.process)
        return self

    def __exit__(self, *_args) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
        self._stack.close()


class ActualBudgetRunController:
    def __init__(
        self,
        root: Path,
        repository_root: Path,
        *,
        max_new_turns: int | None = None,
        before_default: Callable[[SuiteSpec], None] | None = None,
    ) -> None:
        if max_new_turns is not None and max_new_turns < 1:
            raise ValueError("max_new_turns 必须大于 0")
        self.root = root
        self.repository_root = repository_root
        self.max_new_turns = max_new_turns
        self.before_default = before_default
        self.state_path = root / "runtime" / "benchmark-state.json"
        self.state = self._load_state()

    def _load_state(self) -> dict:
        if self.state_path.is_file():
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            if state.get("schema_version") != SCHEMA_VERSION:
                raise RuntimeError(
                    "benchmark state 版本不匹配，请使用新的 run-id 重新 prepare"
                )
            return state
        return {"schema_version": SCHEMA_VERSION, "profile": {}, "suites": {}}

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        _save(self.state_path, self.state)

    def run(self, suite_keys: list[str]) -> dict:
        with BenchmarkServer(self.root, self.repository_root) as server:
            from acceptance.api import AcceptanceApi

            api = AcceptanceApi(server.api_root)
            try:
                profile = self._profile(api)
                for key in suite_keys:
                    self._run_suite(api, profile, SUITES[key])
            finally:
                api.close()
        return self.state

    def _profile(self, api) -> dict:
        existing = self.state.get("profile") or {}
        if existing.get("id"):
            profiles = api.json("GET", "/model-profiles")
            found = next(
                (item for item in profiles if item["id"] == existing["id"]),
                None,
            )
            if found:
                return found
        profile = api.clone_remote_profile(
            provider=MODEL_PROVIDER,
            model=MODEL_NAME,
            context_window=MODEL_CONTEXT_WINDOW,
            name="Actual Budget benchmark 200K",
        )
        self.state["profile"] = {
            key: profile[key]
            for key in (
                "id",
                "provider",
                "model",
                "context_window",
                "max_output_tokens",
            )
        }
        self.save()
        return profile

    def _run_suite(self, api, profile: dict, spec: SuiteSpec) -> None:
        workspace_state = json.loads(
            (self.root / "workspace.json").read_text(encoding="utf-8")
        )
        workspace = Path(workspace_state["workspaces"][spec.key]["root"])
        suite = self.state["suites"].setdefault(
            spec.key,
            {
                "workspace": str(workspace),
                "project_id": "",
                "conversation_id": "",
                "plan": None,
                "turns": [],
                "samples": [],
                "status": "pending",
            },
        )
        if not suite["project_id"]:
            project = api.create_project(workspace, f"Actual Budget {spec.key}")
            conversation = api.create_conversation(
                project["id"],
                profile["id"],
                spec.title,
                thinking_effort=BENCHMARK_THINKING_EFFORT,
                agent_mode="plan",
            )
            suite["project_id"] = project["id"]
            suite["conversation_id"] = conversation["id"]
            self.save()
        if suite["status"] == "failed":
            return
        if not suite["plan"]:
            self._run_plan(api, suite, spec, workspace)
            if suite["plan"]["status"] != "succeeded":
                suite["status"] = "failed"
                self._save_suite_evidence(spec, suite)
                return
        if self.before_default:
            self.before_default(spec)
        api.json(
            "PATCH",
            f"/conversations/{suite['conversation_id']}",
            json={"agent_mode": "default"},
        )
        completed_new_turns = 0
        for index, prompt in enumerate(spec.prompts, start=1):
            if len(suite["turns"]) >= index:
                continue
            if spec.key == "main" and index > 1:
                l3_count = self._l3_count(suite["conversation_id"])
                if l3_count >= 2:
                    break
            self._run_turn(api, suite, spec, prompt, index)
            if suite["turns"][-1]["status"] != "succeeded":
                break
            completed_new_turns += 1
            if spec.key == "main" and self._l3_count(suite["conversation_id"]) > 3:
                break
            if (
                self.max_new_turns is not None
                and completed_new_turns >= self.max_new_turns
            ):
                break
        l3_count = self._l3_count(suite["conversation_id"])
        suite["l3_count"] = l3_count
        has_remaining_prompts = len(suite["turns"]) < len(spec.prompts)
        suite["status"] = (
            "failed"
            if any(turn["status"] != "succeeded" for turn in suite["turns"])
            else "context_efficiency_failed"
            if spec.key == "main" and l3_count > 3
            else "awaiting_validation"
            if (
                has_remaining_prompts
                and self.max_new_turns is not None
                and completed_new_turns >= self.max_new_turns
            )
            else "inconclusive_length"
            if spec.key == "main" and l3_count < 2
            else "completed"
        )
        self._save_suite_evidence(spec, suite)
        self.save()

    def _save_suite_evidence(self, spec: SuiteSpec, suite: dict) -> None:
        evidence = collect_conversation_evidence(suite["conversation_id"])
        evidence["benchmark"] = {
            "schema_version": SCHEMA_VERSION,
            "plan": suite["plan"],
            "provider_500_segments": suite.get("segments", []),
            "runtime_samples": suite.get("samples", []),
        }
        save_evidence(self.root / "evidence" / f"{spec.key}.json", evidence)
        self.save()

    @staticmethod
    def _workspace_signature(workspace: Path) -> dict[str, str]:
        def git(*arguments: str) -> str:
            return subprocess.run(
                ["git", *arguments],
                cwd=workspace,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=True,
            ).stdout

        return {
            "head": git("rev-parse", "HEAD").strip(),
            "status": git("status", "--porcelain=v1", "-z"),
        }

    def _run_plan(
        self,
        api,
        suite: dict,
        spec: SuiteSpec,
        workspace: Path,
    ) -> None:
        pending = suite.get("pending_plan")
        if pending:
            accepted = {"id": pending["run_id"], "status": pending["status"]}
            before = pending["workspace_before"]
        else:
            before = self._workspace_signature(workspace)
            accepted = api.start_run(
                suite["conversation_id"],
                spec.plan_prompt,
                requested_skill=spec.skill,
                skill_arguments="Ocean Depths" if spec.key == "theme" else "",
                thinking_effort=BENCHMARK_THINKING_EFFORT,
                agent_mode="plan",
            )
            suite["pending_plan"] = {
                "run_id": accepted["id"],
                "status": accepted["status"],
                "provider_500_retries": 0,
                "workspace_before": before,
            }
            self.save()
        plan = self._wait_with_provider_retries(
            api,
            suite,
            spec,
            accepted,
            label="plan",
            pending_key="pending_plan",
        )
        changes = api.json("GET", f"/runs/{plan['run_id']}/workspace-changes")
        plan.update(
            {
                "workspace_before": before,
                "workspace_after": self._workspace_signature(workspace),
                "audited_change_count": len(changes["changes"]),
            }
        )
        suite["plan"] = plan
        suite.pop("pending_plan", None)
        self.save()

    def _run_turn(
        self,
        api,
        suite: dict,
        spec: SuiteSpec,
        prompt: str,
        turn_number: int,
    ) -> None:
        pending = suite.get("pending_turn")
        if pending:
            if pending["turn"] != turn_number:
                raise RuntimeError(f"{spec.key} 存在不一致的待恢复 Run")
            accepted = {"id": pending["run_id"], "status": pending["status"]}
        else:
            accepted = api.start_run(
                suite["conversation_id"],
                prompt,
                requested_skill=spec.skill,
                skill_arguments="Ocean Depths" if spec.key == "theme" else "",
                thinking_effort=BENCHMARK_THINKING_EFFORT,
                agent_mode="default",
            )
            suite["pending_turn"] = {
                "turn": turn_number,
                "run_id": accepted["id"],
                "status": accepted["status"],
                "provider_500_retries": 0,
            }
            self.save()
        turn = self._wait_with_provider_retries(
            api,
            suite,
            spec,
            accepted,
            label=f"turn={turn_number}",
            pending_key="pending_turn",
        )
        turn["turn"] = turn_number
        suite["turns"].append(turn)
        suite.pop("pending_turn", None)
        self.save()

    def _wait_with_provider_retries(
        self,
        api,
        suite: dict,
        spec: SuiteSpec,
        accepted: dict,
        *,
        label: str,
        pending_key: str,
    ) -> dict:
        retries = int(suite[pending_key]["provider_500_retries"])
        while True:
            record = self._wait_run(
                api,
                suite,
                spec,
                accepted,
                label=label,
            )
            provider_500 = record["status"] == "failed" and bool(
                _PROVIDER_500.search(record["error"])
            )
            if not provider_500 or retries >= PROVIDER_500_RETRY_LIMIT:
                record["provider_500_retries"] = retries
                return record
            restarted = api.restart_run(record["run_id"])
            retries += 1
            suite.setdefault("segments", []).append(
                {
                    **record,
                    "operation": label,
                    "recovery": "provider_500_restart",
                    "retry_number": retries,
                    "restart_run_id": restarted["id"],
                }
            )
            accepted = {"id": restarted["id"], "status": restarted["status"]}
            suite[pending_key].update(
                {
                    "run_id": restarted["id"],
                    "status": restarted["status"],
                    "provider_500_retries": retries,
                    "restart_of_run_id": record["run_id"],
                }
            )
            self.save()

    def _wait_run(
        self,
        api,
        suite: dict,
        spec: SuiteSpec,
        accepted: dict,
        *,
        label: str,
    ) -> dict:
        record = {
            "run_id": accepted["id"],
            "status": accepted["status"],
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
        deadline = time.monotonic() + spec.timeout_seconds
        approvals_seen: set[str] = set()
        while time.monotonic() < deadline:
            run = api.json("GET", f"/runs/{accepted['id']}")
            sample = {
                "observed_at": datetime.now(timezone.utc).isoformat(),
                "run_id": run["id"],
                "status": run["status"],
                "context_epoch": run["context_epoch"],
                "context_used_tokens": run["context_used_tokens"],
                "model_calls": run["model_calls"],
                "tool_calls": run["tool_calls_used"],
            }
            prior = suite["samples"][-1] if suite["samples"] else None
            signature = {key: value for key, value in sample.items() if key != "observed_at"}
            prior_signature = (
                {key: value for key, value in prior.items() if key != "observed_at"}
                if prior
                else None
            )
            if signature != prior_signature:
                suite["samples"].append(sample)
                self.save()
                print(
                    f"suite={spec.key} {label} "
                    f"epoch={sample['context_epoch']} "
                    f"context={sample['context_used_tokens']} "
                    f"tools={sample['tool_calls']} status={sample['status']}",
                    flush=True,
                )
            if run["status"] == "awaiting_approval":
                for approval in run.get("pending_approvals") or []:
                    if approval["id"] in approvals_seen:
                        continue
                    approvals_seen.add(approval["id"])
                    api.json(
                        "POST",
                        f"/runs/{run['id']}/approvals/{approval['id']}",
                        json={"decision": benchmark_approval(approval)},
                    )
            if run["status"] in TERMINAL:
                record.update(
                    {
                        "status": run["status"],
                        "error": run.get("error") or "",
                        "context_epoch": run["context_epoch"],
                        "model_calls": run["model_calls"],
                        "tool_calls": run["tool_calls_used"],
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
                return record
            time.sleep(0.5)
        api.json("POST", f"/runs/{accepted['id']}/cancel")
        raise TimeoutError(f"{spec.key} {label} 超过运行时限")

    @staticmethod
    def _l3_count(conversation_id: str) -> int:
        from sqlalchemy import func, select

        from app.features.chat.context.models import ContextGeneration
        from app.persistence.database import SessionLocal

        with SessionLocal() as session:
            return int(
                session.scalar(
                    select(func.count(ContextGeneration.id)).where(
                        ContextGeneration.conversation_id == conversation_id,
                        ContextGeneration.reason == "active_pressure",
                    )
                )
                or 0
            )
