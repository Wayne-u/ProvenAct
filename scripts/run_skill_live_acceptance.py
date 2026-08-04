from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
ACCEPTANCE_ROOT = ROOT / "data" / "acceptance"


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _orchestrate() -> int:
    from sqlalchemy import select

    from app.core.config import get_settings
    from app.features.models.credentials import read_api_key
    from app.persistence.database import SessionLocal
    from app.persistence.models import ModelProfile

    with SessionLocal() as session:
        profile = session.scalar(
            select(ModelProfile).where(
                ModelProfile.kind == "chat",
                ModelProfile.provider == "opencode_go",
                ModelProfile.model == "deepseek-v4-flash",
                ModelProfile.is_enabled.is_(True),
                ModelProfile.api_key_ref.is_not(None),
            )
        )
        if profile is None:
            raise RuntimeError("缺少启用且已配置密钥的 DeepSeek Chat 模型")
        key = read_api_key(profile.api_key_ref)
        profile_data = {
            "base_url": profile.base_url,
            "provider": profile.provider,
            "model": profile.model,
            "context_window": str(profile.context_window or 200_000),
            "max_output_tokens": str(profile.max_output_tokens or 16_000),
        }
    output_dir = (ACCEPTANCE_ROOT / f"skill-live-{uuid4().hex[:10]}").resolve()
    output_dir.mkdir(parents=True)
    private_state = output_dir / "private-state"
    user_skills = private_state / "skills"
    user_skills.mkdir(parents=True)
    for name in ("pdf", "playwright", "localrag-skill-probe"):
        source = get_settings().user_skills_dir / name
        if not source.is_dir():
            raise RuntimeError(f"缺少代表性用户 Skill：{name}")
        shutil.copytree(source, user_skills / name)
    environment = os.environ.copy()
    environment.update(
        {
            "SKILL_ACCEPTANCE_CHILD": "1",
            "SKILL_ACCEPTANCE_OUTPUT_DIR": str(output_dir),
            "SKILL_ACCEPTANCE_API_KEY": key,
            "SKILL_ACCEPTANCE_BASE_URL": profile_data["base_url"],
            "SKILL_ACCEPTANCE_PROVIDER": profile_data["provider"],
            "SKILL_ACCEPTANCE_MODEL": profile_data["model"],
            "SKILL_ACCEPTANCE_CONTEXT_WINDOW": profile_data["context_window"],
            "SKILL_ACCEPTANCE_MAX_OUTPUT": profile_data["max_output_tokens"],
            "DATA_DIR": str(output_dir / "state"),
            "PRIVATE_STATE_DIR": str(private_state),
            "WORKSPACE_SNAPSHOT_DIR": str(output_dir / "workspace-snapshots"),
        }
    )
    return subprocess.run(
        [sys.executable, str(Path(__file__).resolve())],
        cwd=ROOT,
        env=environment,
        check=False,
    ).returncode


def _start(api, conversation_id: str, content: str, **skill: str | None) -> dict:
    return api.json(
        "POST",
        f"/conversations/{conversation_id}/runs",
        json={
            "content": content,
            "thinking_effort": "off",
            "references": [],
            "requested_skill": skill.get("requested_skill"),
            "skill_arguments": skill.get("skill_arguments") or "",
        },
    )["run"]


def _require_succeeded(run: dict) -> None:
    if run["status"] != "succeeded":
        raise RuntimeError(f"运行失败：{run['status']} {run.get('error') or ''}".strip())


def _wait_health(port: int) -> None:
    import httpx

    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1).is_success:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError("隔离验收 API 未启动")


def _run_child() -> int:
    from sqlalchemy import select

    from acceptance.api import AcceptanceApi
    from app.persistence.database import SessionLocal
    from app.persistence.startup import init_database
    from app.persistence.models import User

    output_dir = Path(os.environ["SKILL_ACCEPTANCE_OUTPUT_DIR"]).resolve()
    artifact = output_dir / "result.json"
    project_root = output_dir / "project"
    project_root.mkdir()
    install_source = project_root / "downloaded" / "live-installed"
    install_source.mkdir(parents=True)
    (install_source / "SKILL.md").write_text(
        "---\n"
        "name: live-installed\n"
        "description: 验证用户级 Skill 安装完成后能被目录重新发现。\n"
        "license: Test only\n"
        "---\n\n"
        "# Live Installed\n\n"
        "返回 LIVE_INSTALLED_OK。\n",
        encoding="utf-8",
    )
    result: dict = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "failed",
        "output_dir": str(output_dir),
    }
    init_database()
    with SessionLocal() as session:
        user = session.scalar(select(User))
        if user is None:
            raise RuntimeError("隔离验收数据库缺少管理员")
        user.must_change_password = False
        session.commit()
    port = _free_port()
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=ROOT / "backend",
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    api = None
    try:
        _wait_health(port)
        api = AcceptanceApi(f"http://127.0.0.1:{port}/api")
        profile = api.json(
            "POST",
            "/model-profiles",
            json={
                "name": "Skill live acceptance",
                "kind": "chat",
                "provider": os.environ["SKILL_ACCEPTANCE_PROVIDER"],
                "base_url": os.environ["SKILL_ACCEPTANCE_BASE_URL"],
                "model": os.environ["SKILL_ACCEPTANCE_MODEL"],
                "context_window": int(os.environ["SKILL_ACCEPTANCE_CONTEXT_WINDOW"]),
                "max_output_tokens": int(os.environ["SKILL_ACCEPTANCE_MAX_OUTPUT"]),
                "api_key": os.environ["SKILL_ACCEPTANCE_API_KEY"],
            },
        )
        profile_id = profile["id"]
        project = api.create_project(project_root, f"Skill live acceptance {uuid4().hex[:8]}")
        skills = api.json("GET", f"/projects/{project['id']}/skills")
        selected = {
            item["name"]: {
                "source": item["source"],
                "enabled": item["enabled"],
                "valid": item["valid"],
            }
            for item in skills
            if item["name"] in {"pdf", "playwright", "localrag-skill-probe"}
        }
        if set(selected) != {"pdf", "playwright", "localrag-skill-probe"}:
            raise RuntimeError(f"代表性用户 Skill 未全部发现：{sorted(selected)}")
        if any(not item["enabled"] or not item["valid"] for item in selected.values()):
            raise RuntimeError(f"代表性用户 Skill 状态无效：{selected}")

        installer_conversation = api.create_conversation(
            project["id"],
            profile_id,
            "自动安装 Skill 验收",
        )
        installer_run = _start(
            api,
            installer_conversation["id"],
            "把当前工作区 downloaded/live-installed 目录中的 Skill 安装到默认范围。",
        )
        installer_done, installer_events = api.wait_run(installer_run["id"], timeout=240)
        _require_succeeded(installer_done)
        installer_skill = installer_done.get("active_skill") or {}
        if (
            installer_skill.get("name") != "skill-installer"
            or installer_skill.get("invocation") != "model"
        ):
            raise RuntimeError(f"skill-installer 未按自动方式激活：{installer_skill}")
        installer_tools = [
            event["tool"]["tool_name"]
            for event in installer_events
            if event.get("tool")
        ]
        if "install_skill" not in installer_tools:
            raise RuntimeError(f"自动安装未调用 install_skill：{installer_tools}")
        refreshed = {
            item["name"]: item
            for item in api.json("GET", f"/projects/{project['id']}/skills")
        }
        installed = refreshed.get("live-installed")
        if not installed or not installed["valid"] or not installed["enabled"]:
            raise RuntimeError(f"安装后的用户 Skill 状态无效：{installed}")
        if installed["source"] != "user":
            raise RuntimeError(f"默认安装范围不是用户：{installed['source']}")

        automatic = api.create_conversation(project["id"], profile_id, "自动 Skill 验收")
        automatic_run = _start(
            api,
            automatic["id"],
            "请自动使用 pdf Skill，简洁说明它要求的 PDF 处理工作流，不要操作文件。",
        )
        automatic_done, automatic_events = api.wait_run(automatic_run["id"], timeout=240)
        _require_succeeded(automatic_done)
        automatic_skill = automatic_done.get("active_skill") or {}
        if automatic_skill.get("name") != "pdf" or automatic_skill.get("invocation") != "model":
            raise RuntimeError(f"pdf 未按自动方式激活：{automatic_skill}")

        manual = api.create_conversation(project["id"], profile_id, "显式 Skill 验收")
        manual_run = _start(
            api,
            manual["id"],
            "/localrag-skill-probe marker",
            requested_skill="localrag-skill-probe",
            skill_arguments="marker",
        )
        manual_done, manual_events = api.wait_run(manual_run["id"], timeout=240)
        _require_succeeded(manual_done)
        active = manual_done.get("active_skill") or {}
        if active.get("name") != "localrag-skill-probe" or active.get("invocation") != "manual":
            raise RuntimeError(f"探针未按显式方式激活：{active}")
        resource_execution_ids = {
            event["tool"]["id"]
            for event in manual_events
            if (event.get("tool") or {}).get("tool_name") == "read_file"
        }
        messages = api.json("GET", f"/conversations/{manual['id']}/messages")
        answer = next(
            item["content"]
            for item in reversed(messages)
            if item["role"] == "assistant" and item["status"] == "succeeded"
        )
        if not resource_execution_ids or "LOCALRAG_RESOURCE_OK" not in answer:
            raise RuntimeError("探针没有按需读取并返回 resource marker")
        result.update(
            {
                "status": "passed",
                "profile": {"provider": profile["provider"], "model": profile["model"]},
                "skills": selected,
                "installer": {
                    "active_skill": installer_skill,
                    "tools": installer_tools,
                    "installed": {
                        "source": installed["source"],
                        "valid": installed["valid"],
                        "enabled": installed["enabled"],
                    },
                },
                "automatic": {
                    "active_skill": automatic_skill,
                    "skill_catalog_tokens": automatic_done["skill_catalog_tokens"],
                    "active_skill_tokens": automatic_done["active_skill_tokens"],
                    "event_types": [event["event_type"] for event in automatic_events],
                },
                "manual": {
                    "active_skill": active,
                    "skill_catalog_tokens": manual_done["skill_catalog_tokens"],
                    "active_skill_tokens": manual_done["active_skill_tokens"],
                    "resource_reads": len(resource_execution_ids),
                    "answer": answer,
                },
            }
        )
        return 0
    except Exception as exc:
        result["error"] = str(exc)
        return 1
    finally:
        artifact.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        if api:
            api.close()
        server.terminate()
        server.wait(timeout=10)
        print(artifact)


if __name__ == "__main__":
    raise SystemExit(
        _run_child() if os.environ.get("SKILL_ACCEPTANCE_CHILD") == "1" else _orchestrate()
    )
