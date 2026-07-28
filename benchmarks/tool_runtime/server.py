from __future__ import annotations

import os
import socket
import subprocess
from contextlib import ExitStack
from pathlib import Path

from acceptance.context_environment import backup_database, wait_for_health


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


class BenchmarkServer:
    def __init__(
        self,
        root: Path,
        repository_root: Path,
        *,
        environment: dict[str, str] | None = None,
    ) -> None:
        self.root = root
        self.repository_root = repository_root
        self.api_root = ""
        self.process: subprocess.Popen[str] | None = None
        self.environment = environment or {}
        self._stack = ExitStack()

    def __enter__(self):
        runtime = self.root / "runtime"
        data = runtime / "data"
        private = runtime / "private-state"
        database = data / "metadata.db"
        if not database.is_file():
            backup_database(self.repository_root / "data" / "metadata.db", database)
        environment = os.environ.copy()
        environment.update(
            {
                "RAG_DATA_DIR": str(data),
                "RAG_PRIVATE_STATE_DIR": str(private),
                "RAG_WORKSPACE_SNAPSHOT_DIR": str(runtime / "workspace-snapshots"),
                "RAG_ALLOWED_HOSTS": "localhost,127.0.0.1",
                "RAG_AUTO_START": "false",
                **self.environment,
            }
        )
        os.environ.update(
            {key: value for key, value in environment.items() if key.startswith("RAG_")}
        )
        port = _free_port()
        artifacts = self.root / "artifacts"
        artifacts.mkdir(parents=True, exist_ok=True)
        stdout = self._stack.enter_context(
            (artifacts / "backend.stdout.log").open("a", encoding="utf-8")
        )
        stderr = self._stack.enter_context(
            (artifacts / "backend.stderr.log").open("a", encoding="utf-8")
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
