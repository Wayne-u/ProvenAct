from __future__ import annotations

import subprocess
import time
from pathlib import Path

from .api import file_sha256
from .projects import create_context_project


ROOT = Path(__file__).resolve().parents[2]


class ApprovalScenario:
    def _wait_approval(self, run_id: str, timeout: float = 180) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            run = self.api.json("GET", f"/runs/{run_id}")
            if run["status"] == "awaiting_approval":
                return run
            if run["status"] in {"succeeded", "failed", "canceled"}:
                raise RuntimeError(f"运行 {run_id} 未进入审批而结束：{run['status']}")
            time.sleep(0.5)
        raise TimeoutError("未等到 Shell 审批")

    def approval_pipeline(self, record: dict) -> None:
        root = self.workspace_root / "approval-project"
        external = self.workspace_root / "approval-external"
        create_context_project(root)
        external.mkdir()
        (external / "read.txt").write_text("external read works\n", encoding="utf-8")
        project = self.api.create_project(root, "Acceptance Shell approval")
        self.projects.append(project)
        conversation = self.api.create_conversation(
            project["id"], self.profile["id"], "Shell approvals"
        )

        read_run = self.api.start_run(
            conversation["id"],
            "必须调用 shell 且只运行 `Get-Content ..\\approval-external\\read.txt`，返回真实内容。",
        )
        awaiting = self._wait_approval(read_run["id"])
        approval = awaiting["pending_approvals"][0]
        permissions = {item["permission"] for item in approval["permission_requests"]}
        self.require(
            "external_directory_read" in permissions, "工作区外读取单独审批", record
        )
        subprocess.run(
            ["pwsh", "-NoProfile", "-File", str(ROOT / "scripts" / "start.ps1")],
            cwd=ROOT,
            check=True,
            timeout=240,
        )
        awaiting_after = self.api.json("GET", f"/runs/{read_run['id']}")
        self.require(
            awaiting_after["status"] == "awaiting_approval",
            "服务重启后审批仍可恢复",
            record,
        )
        self.api.json(
            "POST",
            f"/runs/{read_run['id']}/approvals/{approval['id']}",
            json={"decision": "once"},
        )
        read_final, read_events = self.api.wait_run(read_run["id"])
        self.record_run(record, "external_read_once_restart", read_final, read_events)
        self.require(
            read_final["status"] == "succeeded", "重启后一次性批准继续成功", record
        )

        write_run = self.api.start_run(
            conversation["id"],
            "必须调用 shell 且只运行 `Set-Content ..\\approval-external\\written.txt 'approved'`。",
        )
        write_awaiting = self._wait_approval(write_run["id"])
        write_approval = write_awaiting["pending_approvals"][0]
        write_permissions = {
            item["permission"] for item in write_approval["permission_requests"]
        }
        self.require(
            "external_directory_write" in write_permissions,
            "工作区外写入单独审批",
            record,
        )
        self.api.json(
            "POST",
            f"/runs/{write_run['id']}/approvals/{write_approval['id']}",
            json={"decision": "conversation"},
        )
        write_final, write_events = self.api.wait_run(write_run["id"])
        self.record_run(
            record, "external_write_conversation", write_final, write_events
        )
        self.require(
            (external / "written.txt").read_text().strip() == "approved",
            "批准后产生写入",
            record,
        )

        _reused, reused_events = self.run_chat(
            record,
            "conversation_grant_reuse",
            conversation["id"],
            "再次调用 shell 且只运行 `Set-Content ..\\approval-external\\written.txt 'approved'`。",
        )
        self.require(
            not any(
                event["event_type"] == "awaiting_approval" for event in reused_events
            ),
            "聊天授权按相同规则复用",
            record,
        )
        self.api.request(
            "POST", f"/conversations/{conversation['id']}/shell-grants/reset"
        )

        rejected = self.api.start_run(
            conversation["id"],
            "必须实际调用 shell 且只运行 "
            "`Set-Content ..\\approval-external\\after-reset.txt 'rejected'`；"
            "不得根据历史消息直接回答。",
        )
        rejected_waiting = self._wait_approval(rejected["id"])
        rejected_approval = rejected_waiting["pending_approvals"][0]
        self.api.json(
            "POST",
            f"/runs/{rejected['id']}/approvals/{rejected_approval['id']}",
            json={"decision": "reject"},
        )
        rejected_final, rejected_events = self.api.wait_run(rejected["id"])
        self.record_run(
            record, "grant_reset_and_reject", rejected_final, rejected_events
        )
        self.require(
            not (external / "after-reset.txt").exists(), "拒绝前后零副作用", record
        )

        _dialect, dialect_events = self.run_chat(
            record,
            "windows_dialect_correction",
            conversation["id"],
            "先尝试 shell 命令 `Get-Content /dev/null`；收到 Windows 方言错误后改用 PowerShell `$null` 语义完成说明。",
        )
        self.require(
            not any(
                event["event_type"] == "awaiting_approval" for event in dialect_events
            ),
            "/dev/null 方言错误不触发审批",
            record,
        )
        record["external_file_sha256"] = file_sha256(external / "written.txt")
