from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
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
    SUITES,
    SuiteSpec,
)


TERMINAL = {"succeeded", "failed", "canceled"}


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
        "RAG_DATA_DIR": str(runtime_data),
        "RAG_PRIVATE_STATE_DIR": str(runtime_private),
        "RAG_WORKSPACE_SNAPSHOT_DIR": str(runtime / "workspace-snapshots"),
        "RAG_ALLOWED_HOSTS": "localhost,127.0.0.1",
        "RAG_AUTO_START": "false",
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
        allow_provider_restart: bool = False,
        max_new_turns: int | None = None,
    ) -> None:
        if max_new_turns is not None and max_new_turns < 1:
            raise ValueError("max_new_turns 必须大于 0")
        self.root = root
        self.repository_root = repository_root
        self.allow_provider_restart = allow_provider_restart
        self.max_new_turns = max_new_turns
        self.state_path = root / "runtime" / "benchmark-state.json"
        self.state = self._load_state()

    def _load_state(self) -> dict:
        if self.state_path.is_file():
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        return {"schema_version": 1, "profile": {}, "suites": {}}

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
                f"Actual Budget {spec.skill}",
                thinking_effort=BENCHMARK_THINKING_EFFORT,
            )
            suite["project_id"] = project["id"]
            suite["conversation_id"] = conversation["id"]
            self.save()
        if suite["status"] == "failed":
            if not self._recover_provider_failure(api, suite):
                return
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
        evidence = collect_conversation_evidence(suite["conversation_id"])
        save_evidence(self.root / "evidence" / f"{spec.key}.json", evidence)
        self.save()

    def _recover_provider_failure(self, api, suite: dict) -> bool:
        if not self.allow_provider_restart or suite.get("provider_restarts", 0):
            return False
        turns = suite.get("turns") or []
        if not turns:
            return False
        failed = turns[-1]
        if (
            failed.get("status") != "failed"
            or "Error code: 500" not in (failed.get("error") or "")
        ):
            return False
        restarted = api.restart_run(failed["run_id"])
        turns.pop()
        suite.setdefault("segments", []).append(
            {
                **failed,
                "recovery": "explicit_provider_restart",
            }
        )
        suite["provider_restarts"] = 1
        suite["pending_turn"] = {
            "turn": failed["turn"],
            "run_id": restarted["id"],
            "status": restarted["status"],
            "restart_of_run_id": failed["run_id"],
        }
        suite["status"] = "pending"
        self.save()
        return True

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
            )
            suite["pending_turn"] = {
                "turn": turn_number,
                "run_id": accepted["id"],
                "status": accepted["status"],
            }
            self.save()
        turn = {
            "turn": turn_number,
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
                    f"suite={spec.key} turn={turn_number} "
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
                turn.update(
                    {
                        "status": run["status"],
                        "error": run.get("error") or "",
                        "context_epoch": run["context_epoch"],
                        "model_calls": run["model_calls"],
                        "tool_calls": run["tool_calls_used"],
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
                suite["turns"].append(turn)
                suite.pop("pending_turn", None)
                self.save()
                return
            time.sleep(0.5)
        api.json("POST", f"/runs/{accepted['id']}/cancel")
        raise TimeoutError(f"{spec.key} 第 {turn_number} 轮超过运行时限")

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
