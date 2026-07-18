from __future__ import annotations

import os
import subprocess
from pathlib import Path

from acceptance.api import AcceptanceApi


ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
PLAYWRIGHT = FRONTEND / "node_modules" / ".bin" / (
    "playwright.cmd" if os.name == "nt" else "playwright"
)


def main() -> int:
    api = AcceptanceApi()
    try:
        environment = os.environ.copy()
        environment.update(api.e2e_environment())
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
