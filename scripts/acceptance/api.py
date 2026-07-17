from __future__ import annotations

import hashlib
import secrets
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from typing import Callable
from uuid import uuid4

import httpx
from sqlalchemy import delete, select


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.features.auth.service import digest  # noqa: E402
from app.persistence.database import SessionLocal  # noqa: E402
from app.persistence.models import AuthSession, User, utcnow  # noqa: E402


TERMINAL_STATUSES = {"succeeded", "failed", "canceled"}
ApprovalHandler = Callable[[dict], str | None]


def approve_internal_opaque(approval: dict) -> str | None:
    risks = set(approval.get("risk_types") or [])
    targets = approval.get("targets") or []
    return "once" if risks and risks <= {"opaque_execution"} and not targets else None


class AcceptanceApi:
    def __init__(self, base_url: str = "http://127.0.0.1:8000/api") -> None:
        self.base_url = base_url.rstrip("/")
        self.session_id = str(uuid4())
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        with SessionLocal() as session:
            user = session.scalar(
                select(User).where(User.must_change_password.is_(False)).limit(1)
            )
            if not user:
                raise RuntimeError("没有已完成初始密码修改的管理员，无法运行 API 验收")
            session.add(
                AuthSession(
                    id=self.session_id,
                    user_id=user.id,
                    token_hash=digest(token),
                    csrf_hash=digest(csrf),
                    expires_at=utcnow() + timedelta(hours=2),
                )
            )
            session.commit()
        self.client = httpx.Client(
            base_url=self.base_url,
            cookies={"rag_session": token, "rag_csrf": csrf},
            headers={"X-CSRF-Token": csrf},
            timeout=120,
        )

    def close(self) -> None:
        self.client.close()
        with SessionLocal() as session:
            session.execute(
                delete(AuthSession).where(AuthSession.id == self.session_id)
            )
            session.commit()

    def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        response = self.client.request(method, path, **kwargs)
        if response.is_error:
            detail = response.text[:2_000]
            raise RuntimeError(f"{method} {path} -> {response.status_code}: {detail}")
        return response

    def json(self, method: str, path: str, **kwargs):
        response = self.request(method, path, **kwargs)
        return response.json() if response.content else None

    def create_project(self, root: Path, name: str) -> dict:
        return self.json(
            "POST",
            "/projects",
            json={"root_path": str(root), "name": name},
        )

    def remote_deepseek_profile(self) -> tuple[dict, dict]:
        profiles = self.json("GET", "/model-profiles")
        candidates = [
            item
            for item in profiles
            if item["kind"] == "chat"
            and item["is_enabled"]
            and item["provider"] == "deepseek"
            and item["has_api_key"]
        ]
        if not candidates:
            raise RuntimeError("没有启用且已配置密钥的 DeepSeek 远程模型")
        profile = candidates[0]
        return profile, self.json("POST", f"/model-profiles/{profile['id']}/test")

    def create_conversation(self, project_id: str, profile_id: str, title: str) -> dict:
        return self.json(
            "POST",
            f"/projects/{project_id}/conversations",
            json={
                "title": title,
                "chat_profile_id": profile_id,
                "thinking_effort": "medium",
            },
        )

    def start_run(
        self,
        conversation_id: str,
        content: str,
        *,
        mode: str = "chat",
        references: list[dict] | None = None,
        max_tool_calls: int = 24,
    ) -> dict:
        payload = {
            "content": content,
            "mode": mode,
            "thinking_effort": "off",
            "references": references or [],
        }
        if mode == "deep_research":
            payload.update({"max_tool_calls": max_tool_calls, "max_parallel_agents": 2})
        return self.json(
            "POST",
            f"/conversations/{conversation_id}/runs",
            json=payload,
        )["run"]

    def wait_run(
        self,
        run_id: str,
        *,
        timeout: float = 900,
        approval_handler: ApprovalHandler | None = None,
    ) -> tuple[dict, list[dict]]:
        deadline = time.monotonic() + timeout
        approvals_seen: set[str] = set()
        while time.monotonic() < deadline:
            run = self.json("GET", f"/runs/{run_id}")
            if run["status"] in TERMINAL_STATUSES:
                return run, self.json("GET", f"/runs/{run_id}/events")
            if run["status"] == "awaiting_approval":
                pending = run.get("pending_approvals") or []
                if not pending or approval_handler is None:
                    return run, self.json("GET", f"/runs/{run_id}/events")
                for approval in pending:
                    if approval["id"] in approvals_seen:
                        continue
                    decision = approval_handler(approval)
                    approvals_seen.add(approval["id"])
                    if decision:
                        self.json(
                            "POST",
                            f"/runs/{run_id}/approvals/{approval['id']}",
                            json={"decision": decision},
                        )
            time.sleep(0.5)
        raise TimeoutError(f"运行 {run_id} 在 {timeout:.0f} 秒内未结束")

    def wait_for_shell_start(self, run_id: str, timeout: float = 90) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            events = self.json("GET", f"/runs/{run_id}/events")
            if any(
                event.get("event_type") == "tool_started"
                and (event.get("tool") or {}).get("tool_name") == "shell"
                for event in events
            ):
                return self.json("GET", f"/runs/{run_id}")
            run = self.json("GET", f"/runs/{run_id}")
            if run["status"] in TERMINAL_STATUSES:
                raise RuntimeError(
                    f"运行 {run_id} 在 Shell 启动前已结束：{run['status']}"
                )
            time.sleep(0.4)
        raise TimeoutError(f"运行 {run_id} 未启动 Shell")

    @staticmethod
    def wait_for_path(path: Path, timeout: float = 15) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if path.exists():
                return
            time.sleep(0.1)
        raise TimeoutError(f"等待文件写入超时：{path.name}")


def file_sha256(path: Path) -> str:
    digest_value = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest_value.update(chunk)
    return digest_value.hexdigest()


def tool_events(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("tool")]


def run_process(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
    )
