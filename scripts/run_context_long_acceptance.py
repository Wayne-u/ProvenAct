from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from acceptance.context_environment import (
    build_project,
    create_git_baseline,
    framework_components,
    wait_for_health,
)
from acceptance.context_evidence import compaction_evidence
from acceptance.context_resume import acceptance_state, unrecorded_head
from acceptance.context_reverts import run_fork_and_revert


ROOT = Path(__file__).resolve().parents[1]
BUSINESS_PROMPT = "用c++写一个深度学习框架，要求能进行mlp cnn trans"
TERMINAL = {"succeeded", "failed", "canceled"}


class ContextAcceptance:
    def __init__(self, port: int, resume: Path | None = None) -> None:
        self.output, self.result = acceptance_state(ROOT, resume)
        self.runtime = self.output / "runtime"
        self.workspaces = self.output / "workspaces"
        self.port = port
        self.api_root = f"http://127.0.0.1:{port}/api"
        self.server: subprocess.Popen | None = None
        self._log_handles = []

    def save(self) -> None:
        (self.output / "result.json").write_text(
            json.dumps(self.result, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @staticmethod
    def require(condition: bool, message: str) -> None:
        if not condition:
            raise AssertionError(message)

    def start_server(self) -> None:
        environment = os.environ.copy()
        stdout = (self.output / "backend.stdout.log").open("a", encoding="utf-8")
        stderr = (self.output / "backend.stderr.log").open("a", encoding="utf-8")
        self._log_handles.extend([stdout, stderr])
        self.server = subprocess.Popen(
            [
                str(ROOT / ".venv" / "Scripts" / "python.exe"),
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
            ],
            cwd=ROOT / "backend",
            env=environment,
            stdout=stdout,
            stderr=stderr,
        )
        wait_for_health(self.api_root, self.server)

    def stop_server(self) -> None:
        if self.server and self.server.poll() is None:
            self.server.terminate()
            try:
                self.server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.server.kill()
                self.server.wait(timeout=10)
        for handle in self._log_handles:
            handle.close()

    def _profile_pair(self, api):
        from sqlalchemy import select

        from app.persistence.database import SessionLocal
        from app.persistence.models import ModelProfile

        profiles = api.json("GET", "/model-profiles")
        source = next(
            (
                item
                for item in profiles
                if item["kind"] == "chat"
                and item["provider"] == "opencode_go"
                and item["is_enabled"]
                and item["has_api_key"]
                and item["model"].casefold().startswith("deepseek-v4")
            ),
            None,
        )
        if not source:
            raise RuntimeError(
                "真实模型不可用：缺少已启用且有密钥的 OpenCode Go DeepSeek"
            )
        tested = api.json("POST", f"/model-profiles/{source['id']}/test")
        self.require(
            tested["ok"] and tested["tools_supported"], "真实模型工具调用测试失败"
        )
        with SessionLocal() as session:
            row = session.scalar(
                select(ModelProfile).where(ModelProfile.id == source["id"])
            )
            compact = ModelProfile(
                id=str(uuid4()),
                name="Context Acceptance 96K",
                kind="chat",
                provider=row.provider,
                base_url=row.base_url,
                model=row.model,
                context_window=96_000,
                max_output_tokens=row.max_output_tokens,
                api_key_ref=row.api_key_ref,
                is_enabled=True,
                is_default=False,
            )
            session.add(compact)
            session.commit()
            compact_id = compact.id
        compact_read = next(
            item
            for item in api.json("GET", "/model-profiles")
            if item["id"] == compact_id
        )
        self.result["profiles"] = [
            {key: source[key] for key in ("id", "provider", "model", "context_window")},
            {
                key: compact_read[key]
                for key in ("id", "provider", "model", "context_window")
            },
        ]
        self.save()
        return source, compact_read

    def _preview(
        self, api, project_id: str, conversation_id: str, profile_id: str
    ) -> dict:
        return api.json(
            "POST",
            f"/projects/{project_id}/context-preview",
            json={
                "profile_id": profile_id,
                "conversation_id": conversation_id,
                "thinking_effort": "off",
                "references": [],
            },
        )

    def _run_prompt(
        self,
        api,
        record: dict,
        prompt: str,
        *,
        timeout: float = 3_600,
    ) -> dict:
        from acceptance.api import approve_internal_opaque
        from app.features.chat.context.models import ContextGeneration, RunCheckpoint
        from app.features.chat.runs.audit import parse_tool_argument_audit
        from app.features.chat.runs.models import (
            ConversationRun,
            RunEvent,
            ToolExecution,
        )
        from app.persistence.database import SessionLocal
        from app.persistence.models import Conversation, Message
        from sqlalchemy import func, select

        pending = unrecorded_head(record)
        self.save()
        with SessionLocal() as session:
            conversation = session.get(Conversation, record["conversation_id"])
            before_generation_id = conversation.current_generation_id
        recovered_terminal = bool(pending and pending[2] in TERMINAL)
        if pending:
            run_id, prompt, _status, _error = pending
            accepted = {"id": run_id}
            before = self._preview(
                api,
                record["project_id"],
                record["conversation_id"],
                record["profile_id"],
            )
        else:
            before = self._preview(
                api,
                record["project_id"],
                record["conversation_id"],
                record["profile_id"],
            )
            accepted = api.start_run(record["conversation_id"], prompt)
        deadline = time.monotonic() + timeout
        seen_approvals: set[str] = set()
        peak_active = self._preview(
            api,
            record["project_id"],
            record["conversation_id"],
            record["profile_id"],
        )["active_tool_context_tokens"]
        while time.monotonic() < deadline:
            run = api.json("GET", f"/runs/{accepted['id']}")
            preview = self._preview(
                api,
                record["project_id"],
                record["conversation_id"],
                record["profile_id"],
            )
            peak_active = max(peak_active, preview["active_tool_context_tokens"])
            if run["status"] in TERMINAL:
                break
            if run["status"] == "awaiting_approval":
                for approval in run["pending_approvals"]:
                    if approval["id"] in seen_approvals:
                        continue
                    decision = approve_internal_opaque(approval)
                    if not decision:
                        raise RuntimeError(
                            "真实业务出现未授权的审批类型："
                            + ",".join(approval["risk_types"])
                        )
                    api.json(
                        "POST",
                        f"/runs/{run['id']}/approvals/{approval['id']}",
                        json={"decision": decision},
                    )
                    seen_approvals.add(approval["id"])
            time.sleep(0.4)
        else:
            raise TimeoutError(f"运行 {accepted['id']} 超时")
        self.require(run["status"] == "succeeded", f"真实运行失败：{run.get('error')}")
        after = self._preview(
            api, record["project_id"], record["conversation_id"], record["profile_id"]
        )
        with SessionLocal() as session:
            db_run = session.get(ConversationRun, run["id"])
            answer = session.get(Message, db_run.assistant_message_id)
            executions = list(
                session.scalars(
                    select(ToolExecution)
                    .where(ToolExecution.run_id == run["id"])
                    .order_by(ToolExecution.created_at, ToolExecution.id)
                )
            )
            events = list(
                session.scalars(
                    select(RunEvent)
                    .where(RunEvent.run_id == run["id"])
                    .order_by(RunEvent.id)
                )
            )
            conversation = session.get(Conversation, record["conversation_id"])
            generation = session.get(
                ContextGeneration, conversation.current_generation_id
            )
            checkpoint_deadline = time.monotonic() + 10
            checkpoint = session.scalar(
                select(RunCheckpoint).where(RunCheckpoint.run_id == run["id"])
            )
            while not checkpoint and time.monotonic() < checkpoint_deadline:
                session.expire_all()
                time.sleep(0.1)
                checkpoint = session.scalar(
                    select(RunCheckpoint).where(RunCheckpoint.run_id == run["id"])
                )
            db_count = session.scalar(
                select(func.count(ToolExecution.id)).where(
                    ToolExecution.run_id == run["id"]
                )
            )
            tool_records = [
                {
                    "id": item.id,
                    "name": item.tool_name,
                    "status": item.status,
                    "arguments": parse_tool_argument_audit(
                        item.arguments_json
                    ).arguments,
                    "artifact_path": json.loads(item.result_json).get("artifact_path")
                    or "",
                    "cache_hit": bool(json.loads(item.result_json).get("cache_hit")),
                }
                for item in executions
            ]
            generation_snapshot = {
                "id": generation.id,
                "generation": generation.generation,
                "reason": generation.reason,
                "after_tokens": generation.after_tokens,
            }
            checkpoint_id = checkpoint.id if checkpoint else ""
            answer_content = answer.content
            tail_tokens = db_run.context_tail_tokens
            handoff_tokens = db_run.context_handoff_tokens
            event_types = [event.event_type for event in events]
        self.require(checkpoint is not None, "终态运行未创建 Context Checkpoint")
        self.require(
            run["tool_execution_count"] == db_count, "API 与数据库工具计数不一致"
        )
        self.require(
            after["active_tool_context_tokens"] == 0, "终态仍残留 active tool token"
        )
        if executions:
            if recovered_terminal:
                self.require(
                    tail_tokens > 0 and handoff_tokens > 0,
                    "恢复的终态工具运行缺少 Tail 或 Handoff",
                )
            else:
                self.require(peak_active > 0, "工具运行期间 active tool token 未增长")
                transferred = (
                    after["conversation_context_tokens"]
                    > before["conversation_context_tokens"]
                    if generation_snapshot["id"] == before_generation_id
                    else generation_snapshot["reason"] == "pressure"
                    and after["used_tokens"] > generation_snapshot["after_tokens"]
                )
                self.require(
                    transferred, "工具运行结束后上下文没有转入 conversation 分类"
                )
        item = {
            "turn": len(record["turns"]) + 1,
            "prompt": prompt,
            "run_id": run["id"],
            "checkpoint_id": checkpoint_id,
            "generation": generation_snapshot["generation"],
            "generation_reason": generation_snapshot["reason"],
            "status": run["status"],
            "answer": answer_content,
            "model_calls": run["model_calls"],
            "input_tokens": run["input_tokens"],
            "cached_input_tokens": run["cached_input_tokens"],
            "tool_execution_count": db_count,
            "tools": tool_records,
            "event_types": event_types,
            "before_budget": before,
            "after_budget": after,
            "peak_active_tool_context_tokens": peak_active,
            "recovered_terminal": recovered_terminal,
        }
        record["turns"].append(item)
        self.save()
        print(
            f"turn={item['turn']} profile={record['profile_name']} "
            f"tools={db_count} generation={generation_snapshot['generation']} status=succeeded",
            flush=True,
        )
        return item

    def _framework_conversation(
        self,
        api,
        profile: dict,
        name: str,
        *,
        max_turns: int,
        record: dict | None = None,
    ) -> dict:
        if record:
            root = Path(record["workspace"])
        else:
            root = self.workspaces / name
            create_git_baseline(root)
            project = api.create_project(root, f"Context acceptance {name}")
            conversation = api.create_conversation(
                project["id"], profile["id"], f"C++ framework {name}"
            )
            record = {
                "name": name,
                "profile_id": profile["id"],
                "profile_name": (
                    f"{profile['provider']}:{profile['model']}:{profile['context_window']}"
                ),
                "project_id": project["id"],
                "conversation_id": conversation["id"],
                "workspace": str(root),
                "turns": [],
            }
            self.result["conversations"].append(record)
        if not record["turns"]:
            self._run_prompt(api, record, BUSINESS_PROMPT)
        build = record.get("build", {"passed": False})
        while len(record["turns"]) < max_turns and (
            max_turns == 12 or not build["passed"]
        ):
            self._run_prompt(api, record, "继续")
            if len(record["turns"]) >= 6:
                build = build_project(
                    root, self.output, f"{name}-turn-{len(record['turns'])}"
                )
                if build["passed"] and max_turns != 12:
                    break
        record["components"] = framework_components(root)
        record["build"] = build
        self.require(len(record["turns"]) >= 6, "未完成原始提示加 5 次继续")
        self.require(all(record["components"].values()), "C++ 框架组件不完整")
        self.require(build["passed"], "C++ 框架未通过独立 configure/build/test")
        self.save()
        return record

    def _tool_probe(self, api, record: dict) -> dict:
        root = Path(record["workspace"])
        probe = root / "acceptance_tool_probe.txt"
        probe.write_text(
            "".join(
                f"READ_TOOL_OUTPUT_MARKER line={index:04d} payload={'x' * 80}\n"
                for index in range(1, 601)
            ),
            encoding="utf-8",
        )
        prompt = (
            "继续。只验证工具链，不修改源码：必须对 acceptance_tool_probe.txt 调用 search_code "
            "搜索 READ_TOOL_OUTPUT_MARKER，再对目录 . 调用一次相同 search_code；然后调用 read_file "
            "读取该文件前 400 行。大结果返回 execution_id 后，必须用同一个 execution_id 调用 "
            "read_tool_output(offset=0,max_chars=8000)，再用返回的 next_offset 读取第二页。完成全部调用后报告。"
        )
        turn = self._run_prompt(api, record, prompt)
        searches = [tool for tool in turn["tools"] if tool["name"] == "search_code"]
        reads = [tool for tool in turn["tools"] if tool["name"] == "read_tool_output"]
        self.require(
            any(item["arguments"].get("path") == probe.name for item in searches),
            "未执行单文件 search_code",
        )
        self.require(
            any(item["arguments"].get("path") == "." for item in searches),
            "未执行目录 search_code",
        )
        self.require(len(reads) >= 2, "read_tool_output 未完成两页读取")
        offsets = [int(item["arguments"].get("offset", -1)) for item in reads]
        self.require(
            0 in offsets and any(offset > 0 for offset in offsets), "分页 offset 未推进"
        )
        artifacts = [tool for tool in turn["tools"] if tool["artifact_path"]]
        self.require(artifacts, "工具大结果没有 Artifact")
        record["tool_probe"] = {
            "run_id": turn["run_id"],
            "search_calls": len(searches),
            "read_tool_output_calls": len(reads),
            "artifact_execution_ids": [tool["id"] for tool in artifacts],
        }
        self.save()
        return turn

    def _fork_and_revert(self, api, record: dict, base: dict) -> None:
        run_fork_and_revert(self, api, record, base)

    def run(self) -> int:
        sys.path.insert(0, str(ROOT / "backend"))
        sys.path.insert(0, str(ROOT / "scripts"))
        try:
            self.start_server()
            from acceptance.api import AcceptanceApi

            api = AcceptanceApi(self.api_root)
            try:
                if self.result["profiles"]:
                    full_profile, compact_profile = self.result["profiles"]
                else:
                    full_profile, compact_profile = self._profile_pair(api)
                primary_record = next(
                    (x for x in self.result["conversations"] if x["name"] == "primary"),
                    None,
                )
                primary = self._framework_conversation(
                    api,
                    full_profile,
                    "primary",
                    max_turns=11,
                    record=primary_record,
                )
                if primary.get("tool_probe"):
                    probe = next(
                        turn
                        for turn in primary["turns"]
                        if turn["run_id"] == primary["tool_probe"]["run_id"]
                    )
                else:
                    probe = self._tool_probe(api, primary)
                if not primary.get("fork_revert"):
                    self._fork_and_revert(api, primary, probe)

                compact_record = next(
                    (
                        x
                        for x in self.result["conversations"]
                        if x["name"] == "compact-96k"
                    ),
                    None,
                )
                compact = self._framework_conversation(
                    api,
                    compact_profile,
                    "compact-96k",
                    max_turns=12,
                    record=compact_record,
                )
                compact["compaction"] = compaction_evidence(
                    compact["conversation_id"],
                    compact["turns"][0]["before_budget"]["input_limit"],
                )
                self.require(
                    compact["compaction"]["tool_compaction_events"] > 0,
                    "96K 真实业务未触发工具压力压缩",
                )
                self.require(
                    compact["compaction"]["l2_calls"] > 0, "96K 真实业务未触发 L2"
                )
                self.require(
                    compact["compaction"]["l3_generations"], "96K 真实业务未触发 L3"
                )
                self.require(
                    all(
                        item["after_ratio_percent"] <= 30
                        for item in compact["compaction"]["l3_generations"]
                    ),
                    "L3 压缩后超过 30%",
                )
                self.require(
                    any(
                        item["before_ratio_percent"] >= 82
                        for item in compact["compaction"]["l3_generations"]
                    ),
                    "L3 没有从真实 ≥82% 请求触发",
                )
                self.result["status"] = "passed"
            finally:
                api.close()
        except Exception as exc:
            self.result["status"] = "failed"
            self.result["error"] = str(exc)
            self.result["traceback"] = traceback.format_exc()
        finally:
            self.result["finished_at"] = datetime.now(timezone.utc).isoformat()
            self.save()
            self.stop_server()
            print(f"验收记录：{self.output / 'result.json'}", flush=True)
        return 0 if self.result["status"] == "passed" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="上下文重构真实 C++ 长程业务验收")
    parser.add_argument("--port", type=int, default=8011)
    parser.add_argument("--resume", type=Path)
    args = parser.parse_args()
    return ContextAcceptance(args.port, args.resume).run()


if __name__ == "__main__":
    raise SystemExit(main())
