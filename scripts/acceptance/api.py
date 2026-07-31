from __future__ import annotations

import hashlib
import json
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
from app.persistence.models import AuthSession, ModelProfile, User, utcnow  # noqa: E402


TERMINAL_STATUSES = {"succeeded", "failed", "canceled"}
ApprovalHandler = Callable[[dict], str | None]


def approve_internal_opaque(approval: dict) -> str | None:
    risks = set(approval.get("risk_types") or [])
    targets = approval.get("targets") or []
    if risks == {"doom_loop"} and not targets:
        return "reject"
    return "once" if risks and risks <= {"opaque_execution"} and not targets else None


class AcceptanceApi:
    def __init__(self, base_url: str = "http://127.0.0.1:8000/api") -> None:
        self.base_url = base_url.rstrip("/")
        self.session_id = str(uuid4())
        self._token = secrets.token_urlsafe(32)
        self._csrf = secrets.token_urlsafe(24)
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
                    token_hash=digest(self._token),
                    csrf_hash=digest(self._csrf),
                    expires_at=utcnow() + timedelta(hours=2),
                )
            )
            session.commit()
        self.client = httpx.Client(
            base_url=self.base_url,
            cookies={"rag_session": self._token, "rag_csrf": self._csrf},
            headers={"X-CSRF-Token": self._csrf},
            timeout=900,
        )

    def e2e_environment(self) -> dict[str, str]:
        return {
            "E2E_SESSION_TOKEN": self._token,
            "E2E_CSRF_TOKEN": self._csrf,
        }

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

    def _enabled_remote_profiles(self) -> list[dict]:
        profiles = self.json("GET", "/model-profiles")
        return [
            item
            for item in profiles
            if item["kind"] == "chat" and item["is_enabled"] and item["has_api_key"]
        ]

    def remote_context_profiles(self) -> list[dict]:
        enabled = self._enabled_remote_profiles()
        deepseek = next(
            (
                item
                for item in enabled
                if item["provider"] == "opencode_go"
                and item["model"].casefold().startswith("deepseek-v4")
            ),
            None,
        )
        mimo = next(
            (
                item
                for item in enabled
                if item["provider"] == "opencode_go"
                and "mimo-v2.5" in item["model"].casefold()
            ),
            None,
        )
        missing = [
            label
            for label, profile in (
                ("OpenCode Go DeepSeek V4", deepseek),
                ("OpenCode Go MiMo 2.5", mimo),
            )
            if profile is None
        ]
        if missing:
            raise RuntimeError("缺少启用且已配置密钥的远程模型：" + "、".join(missing))
        return [deepseek, mimo]

    def remote_deepseek_profile(self) -> tuple[dict, dict]:
        profile = next(
            (
                item
                for item in self._enabled_remote_profiles()
                if item["provider"] == "deepseek"
            ),
            None,
        )
        if profile is None:
            raise RuntimeError("没有启用且已配置密钥的 DeepSeek 远程模型")
        return profile, self.json("POST", f"/model-profiles/{profile['id']}/test")

    def clone_remote_profile(
        self,
        *,
        provider: str,
        model: str,
        context_window: int,
        name: str,
    ) -> dict:
        source = next(
            (
                item
                for item in self._enabled_remote_profiles()
                if item["provider"] == provider
                and item["model"].casefold() == model.casefold()
            ),
            None,
        )
        if source is None:
            raise RuntimeError(
                f"缺少启用且已配置密钥的远程模型：{provider}/{model}"
            )
        tested = self.json("POST", f"/model-profiles/{source['id']}/test")
        if not tested["ok"] or not tested["tools_supported"]:
            raise RuntimeError("真实模型工具调用连通性测试失败")
        with SessionLocal() as session:
            row = session.get(ModelProfile, source["id"])
            profile = ModelProfile(
                id=str(uuid4()),
                name=name,
                kind=row.kind,
                provider=row.provider,
                base_url=row.base_url,
                model=row.model,
                context_window=context_window,
                max_output_tokens=row.max_output_tokens,
                api_key_ref=row.api_key_ref,
                is_enabled=True,
                is_default=False,
            )
            session.add(profile)
            session.commit()
            profile_id = profile.id
        return next(
            item for item in self.json("GET", "/model-profiles") if item["id"] == profile_id
        )

    def create_conversation(
        self,
        project_id: str,
        profile_id: str,
        title: str,
        *,
        thinking_effort: str = "medium",
        permission_mode: str = "auto",
        agent_mode: str = "default",
    ) -> dict:
        return self.json(
            "POST",
            f"/projects/{project_id}/conversations",
            json={
                "title": title,
                "chat_profile_id": profile_id,
                "thinking_effort": thinking_effort,
                "permission_mode": permission_mode,
                "agent_mode": agent_mode,
            },
        )

    def start_run(
        self,
        conversation_id: str,
        content: str,
        *,
        references: list[dict] | None = None,
        requested_skill: str | None = None,
        skill_arguments: str = "",
        thinking_effort: str = "off",
        permission_mode: str | None = None,
        agent_mode: str | None = None,
    ) -> dict:
        payload = {
            "content": content,
            "thinking_effort": thinking_effort,
            "references": references or [],
            "requested_skill": requested_skill,
            "skill_arguments": skill_arguments,
        }
        if permission_mode is not None:
            payload["permission_mode"] = permission_mode
        if agent_mode is not None:
            payload["agent_mode"] = agent_mode
        return self.json(
            "POST",
            f"/conversations/{conversation_id}/runs",
            data={"payload": json.dumps(payload, ensure_ascii=False)},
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

    def restart_run(self, run_id: str) -> dict:
        return self.json("POST", f"/runs/{run_id}/restart")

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
