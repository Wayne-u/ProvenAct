from __future__ import annotations

import os
import socket
import subprocess
from pathlib import Path

from acceptance.api import AcceptanceApi


ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
PLAYWRIGHT = FRONTEND / "node_modules" / ".bin" / (
    "playwright.cmd" if os.name == "nt" else "playwright"
)


def _free_port(exclude: set[int] | None = None) -> int:
    excluded = exclude or set()
    while True:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        if port not in excluded:
            return port


def main() -> int:
    api_port = _free_port()
    frontend_port = _free_port({api_port})
    api = AcceptanceApi(f"http://127.0.0.1:{api_port}/api")
    try:
        environment = os.environ.copy()
        environment.update(
            {
                **api.e2e_environment(),
                "E2E_API_PORT": str(api_port),
                "E2E_FRONTEND_PORT": str(frontend_port),
                "E2E_BASE_URL": f"http://127.0.0.1:{frontend_port}",
                "VITE_API_TARGET": f"http://127.0.0.1:{api_port}",
            }
        )
        completed = subprocess.run(
            [str(PLAYWRIGHT), "test"],
            cwd=FRONTEND,
            env=environment,
            check=False,
        )
        return completed.returncode
    finally:
        api.close()


if __name__ == "__main__":
    raise SystemExit(main())
