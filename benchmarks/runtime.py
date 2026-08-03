from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable


ROOT = Path(__file__).resolve().parents[1]
BENCHMARK_ROOT = ROOT / "benchmarks"
RESULTS_ROOT = BENCHMARK_ROOT / "results"


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def new_run_id(suite: str) -> str:
    return f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{suite}"


@dataclass
class RunStore:
    root: Path

    @classmethod
    def create(cls, suite: str, run_id: str | None = None) -> "RunStore":
        root = RESULTS_ROOT / (run_id or new_run_id(suite))
        root.mkdir(parents=True, exist_ok=True)
        return cls(root)

    def case_path(self, benchmark: str, case_id: str) -> Path:
        safe = "".join(
            character if character.isalnum() or character in "-_." else "-"
            for character in case_id
        )
        return self.root / benchmark / "cases" / f"{safe}.json"

    def completed(self, benchmark: str, case_id: str) -> dict | None:
        path = self.case_path(benchmark, case_id)
        if not path.is_file():
            return None
        result = read_json(path)
        return result if result.get("status") == "completed" else None

    def save_case(self, benchmark: str, case_id: str, result: dict) -> None:
        write_json(self.case_path(benchmark, case_id), result)

    def case_results(self, benchmark: str) -> list[dict]:
        directory = self.root / benchmark / "cases"
        if not directory.is_dir():
            return []
        return [read_json(path) for path in sorted(directory.glob("*.json"))]


def reset_incomplete_workspace(workspace: Path, boundary: Path) -> None:
    boundary = boundary.resolve()
    target = workspace.resolve()
    if target == boundary or not target.is_relative_to(boundary):
        raise RuntimeError(f"拒绝清理运行目录外的 workspace: {target}")
    if workspace.is_symlink():
        workspace.unlink()
    elif workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True)


def ensure_project(api, workspace: Path, name: str) -> dict:
    root = workspace.resolve()
    for project in api.json("GET", "/projects"):
        if Path(project["root_path"]).resolve() == root:
            return project
    return api.create_project(workspace, name)


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


class IsolatedServer:
    def __init__(self, run_root: Path) -> None:
        self.run_root = run_root
        self.api_root = ""
        self.process: subprocess.Popen[str] | None = None
        self._stack = ExitStack()
        self._previous_environment: dict[str, str | None] = {}

    def __enter__(self) -> "IsolatedServer":
        sys_path = str(ROOT / "scripts" / "acceptance")
        if sys_path not in os.sys.path:
            os.sys.path.insert(0, sys_path)
        from context_environment import backup_database, wait_for_health

        runtime = self.run_root / "runtime"
        data = runtime / "data"
        database = data / "metadata.db"
        if not database.is_file():
            backup_database(ROOT / "data" / "metadata.db", database)
        environment = os.environ.copy()
        environment.update(
            {
                "DATA_DIR": str(data),
                "PRIVATE_STATE_DIR": str(runtime / "private-state"),
                "WORKSPACE_SNAPSHOT_DIR": str(runtime / "workspace-snapshots"),
                "ALLOWED_HOSTS": "localhost,127.0.0.1",
                "RAG_AUTO_START": "false",
                "AGENT_RUN_PARALLELISM": "1",
                "AGENT_TOOL_PARALLELISM": "4",
                "LOCAL_INFERENCE_PARALLELISM": "1",
                "SHELL_PROCESS_PARALLELISM": "4",
                "SHELL_FOREGROUND_YIELD_SECONDS": "1",
                "PYTHONPATH": str(ROOT),
                "PYTEST_PLUGINS": "benchmarks.provenact_harness.runtime_delay_plugin",
                "PROVENACT_BENCH_DELAY_TEST": "test_partner_integration.py",
                "PROVENACT_BENCH_DELAY_SECONDS": "24",
            }
        )
        for key in ("DATA_DIR", "PRIVATE_STATE_DIR", "WORKSPACE_SNAPSHOT_DIR"):
            self._previous_environment[key] = os.environ.get(key)
            os.environ[key] = environment[key]
        port = _free_port()
        artifacts = self.run_root / "artifacts"
        artifacts.mkdir(parents=True, exist_ok=True)
        stdout = self._stack.enter_context(
            (artifacts / "backend.stdout.log").open("a", encoding="utf-8")
        )
        stderr = self._stack.enter_context(
            (artifacts / "backend.stderr.log").open("a", encoding="utf-8")
        )
        self.process = subprocess.Popen(
            [
                str(ROOT / ".venv" / "Scripts" / "python.exe"),
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=ROOT / "backend",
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
        for key, value in self._previous_environment.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def acceptance_api(base_url: str):
    sys_path = str(ROOT / "scripts" / "acceptance")
    if sys_path not in os.sys.path:
        os.sys.path.insert(0, sys_path)
    from api import AcceptanceApi, AuthSession, SessionLocal, utcnow

    client = AcceptanceApi(base_url)
    with SessionLocal() as session:
        auth_session = session.get(AuthSession, client.session_id)
        if auth_session is None:
            raise RuntimeError("评测 API 会话创建失败")
        auth_session.expires_at = utcnow() + timedelta(days=14)
        session.commit()
    return client


def wait_agent_run(api, run_id: str, *, timeout: int):
    from api import approve_internal_opaque

    def decide(approval: dict) -> str:
        return approve_internal_opaque(approval) or "reject"

    try:
        return api.wait_run(
            run_id,
            timeout=timeout,
            approval_handler=decide,
        )
    except TimeoutError:
        api.json("POST", f"/runs/{run_id}/cancel")
        run = api.json("GET", f"/runs/{run_id}")
        run["status"] = "timed_out"
        run["timeout_seconds"] = timeout
        events = api.json("GET", f"/runs/{run_id}/events")
        return run, events


def profile_or_raise(api, profile_id: str) -> dict:
    profiles = api.json("GET", "/model-profiles")
    profile = next((item for item in profiles if item["id"] == profile_id), None)
    if profile is None:
        raise RuntimeError(f"模型配置不存在: {profile_id}")
    if not profile["is_enabled"] or not profile["has_api_key"]:
        raise RuntimeError(f"模型配置未启用或没有密钥: {profile_id}")
    if profile["kind"] != "chat":
        raise RuntimeError(f"模型配置不是 chat 类型: {profile_id}")
    return profile


@dataclass(frozen=True)
class AgentCaseSession:
    api: Any
    conversation_id: str

    @classmethod
    def create(
        cls,
        api,
        workspace: Path,
        profile_id: str,
        project_name: str,
        conversation_title: str,
        thinking_effort: str,
    ) -> "AgentCaseSession":
        project = ensure_project(api, workspace, project_name)
        conversation = api.create_conversation(
            project["id"],
            profile_id,
            conversation_title,
            thinking_effort=(
                "medium" if thinking_effort == "off" else thinking_effort
            ),
            permission_mode="full_access",
            agent_mode="default",
        )
        return cls(api, conversation["id"])

    def run(
        self,
        prompt: str,
        *,
        timeout: int,
        thinking_effort: str,
        requested_skill: str | None = None,
        on_started: Callable[[dict], None] | None = None,
    ) -> tuple[dict, list[dict]]:
        started = self.api.start_run(
            self.conversation_id,
            prompt,
            requested_skill=requested_skill,
            thinking_effort=thinking_effort,
            permission_mode="full_access",
        )
        if on_started:
            on_started(started)
        return wait_agent_run(self.api, started["id"], timeout=timeout)

    def messages(self) -> list[dict]:
        return self.api.json(
            "GET", f"/conversations/{self.conversation_id}/messages"
        )
