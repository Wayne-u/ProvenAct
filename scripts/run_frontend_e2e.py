from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from uuid import uuid4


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
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    acceptance_root = (ROOT / "data" / "acceptance").resolve()
    state_root = (acceptance_root / f"frontend-e2e-{uuid4().hex}").resolve()
    if state_root.parent != acceptance_root:
        raise RuntimeError("E2E 状态目录越界")
    state_root.mkdir(parents=True)
    os.environ.update(
        {
            "DATA_DIR": str(state_root / "data"),
            "PRIVATE_STATE_DIR": str(state_root / "private-state"),
            "WORKSPACE_SNAPSHOT_DIR": str(state_root / "workspace-snapshots"),
            "KEYRING_SERVICE_NAME": f"provenact-{state_root.name}",
        }
    )
    from acceptance.api import AcceptanceApi
    from app.core.credentials import delete_secret
    from app.features.models.credentials import delete_api_key, save_api_key
    from app.features.network.service import PROVIDERS, credential_reference
    from app.persistence.database import SessionLocal, engine
    from app.persistence.startup import init_database
    from app.persistence.models import ModelProfile, User

    init_database()
    api_port = _free_port()
    frontend_port = _free_port({api_port})
    model_port = _free_port({api_port, frontend_port})
    with SessionLocal() as session:
        user = session.query(User).one()
        user.must_change_password = False
        default_profile = ModelProfile(
            name="E2E Chat",
            kind="chat",
            provider="openai_compatible",
            base_url=f"http://127.0.0.1:{model_port}/v1",
            model="skill-e2e",
            context_window=64_000,
            max_output_tokens=1_024,
            is_enabled=True,
            is_default=True,
        )
        session.add(default_profile)
        session.flush()
        default_profile.api_key_ref = default_profile.id
        save_api_key(default_profile.id, "skill-e2e-key")
        session.commit()

    api = AcceptanceApi(f"http://127.0.0.1:{api_port}/api")
    process: subprocess.Popen[str] | None = None
    try:
        environment = os.environ.copy()
        environment.update(
            {
                **api.e2e_environment(),
                "E2E_API_PORT": str(api_port),
                "E2E_FRONTEND_PORT": str(frontend_port),
                "E2E_SKILL_MODEL_PORT": str(model_port),
                "E2E_SKILL_MODEL_URL": f"http://127.0.0.1:{model_port}/v1",
                "E2E_BASE_URL": f"http://127.0.0.1:{frontend_port}",
                "VITE_API_TARGET": f"http://127.0.0.1:{api_port}",
            }
        )
        process = subprocess.Popen(
            [str(PLAYWRIGHT), "test", *sys.argv[1:]],
            cwd=FRONTEND,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if process.stdout is None:
            raise RuntimeError("Playwright 输出管道未创建")
        for line in process.stdout:
            print(line, end="", flush=True)
        return process.wait()
    finally:
        if process and process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        api.close()
        delete_api_key(default_profile.id)
        for provider in PROVIDERS:
            delete_secret(credential_reference(provider))
        engine.dispose()
        if state_root.parent != acceptance_root or not state_root.name.startswith("frontend-e2e-"):
            raise RuntimeError("拒绝清理非 E2E 状态目录")
        shutil.rmtree(state_root)


if __name__ == "__main__":
    raise SystemExit(main())
