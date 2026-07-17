import json
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from acceptance.api import (  # noqa: E402
    AcceptanceApi,
    approve_internal_opaque,
    file_sha256,
    run_process,
    tool_events,
)
from acceptance.approval import ApprovalScenario  # noqa: E402
from acceptance.lifecycle import (  # noqa: E402
    cleanup_acceptance_resources,
    preserve_run_artifacts,
)
from acceptance.projects import (  # noqa: E402
    CPP_TASK,
    CPP_CONTINUE,
    PYTHON_CONTINUE,
    PYTHON_TASK,
    REACT_TASK,
    REACT_CONTINUE,
    create_cpp_project,
    create_python_project,
    create_rag_project,
    create_react_project,
)


class FullChainAcceptance(ApprovalScenario):
    def __init__(self) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.output_dir = ROOT / "data" / "acceptance" / stamp
        self.output_dir.mkdir(parents=True, exist_ok=False)
        self.workspace_root = Path(tempfile.mkdtemp(prefix="local-rag-acceptance-"))
        self.api = AcceptanceApi()
        self.profile: dict | None = None
        self.projects: list[dict] = []
        self.knowledge_bases: list[dict] = []
        self.run_ids: list[str] = []
        self.result = {
            "started_at": datetime.now(timezone.utc).isoformat(),
            "workspace_root": str(self.workspace_root),
            "profile": {},
            "stages": [],
            "cleanup": {},
        }

    def save(self) -> None:
        (self.output_dir / "result.json").write_text(
            json.dumps(self.result, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )

    def stage(self, name: str, action) -> None:
        record = {"name": name, "status": "running", "runs": [], "assertions": []}
        self.result["stages"].append(record)
        self.save()
        print(f"\n=== {name} ===", flush=True)
        started = time.monotonic()
        try:
            action(record)
            record["status"] = "passed"
        except Exception as exc:
            record["status"] = "failed"
            record["error"] = str(exc)
            record["traceback"] = traceback.format_exc()
            print(f"FAILED: {exc}", flush=True)
        record["elapsed_seconds"] = round(time.monotonic() - started, 3)
        self.save()

    def record_run(
        self, record: dict, label: str, run: dict, events: list[dict]
    ) -> None:
        latest_tools: dict[str, dict] = {}
        for event in tool_events(events):
            tool = event["tool"]
            latest_tools[tool["id"]] = {
                "name": tool["tool_name"],
                "status": tool["status"],
                "summary": tool["summary"],
                "error": tool["error"],
                "parameters": tool["parameters"],
                "results": tool["results"],
            }
        value = {
            "label": label,
            "id": run["id"],
            "retry_of_run_id": run.get("retry_of_run_id"),
            "status": run["status"],
            "stage": run["stage"],
            "error": run.get("error"),
            "input_tokens": run["input_tokens"],
            "output_tokens": run["output_tokens"],
            "reasoning_tokens": run["reasoning_tokens"],
            "cached_input_tokens": run["cached_input_tokens"],
            "model_calls": run["model_calls"],
            "peak_input_tokens": run["peak_input_tokens"],
            "tool_calls_used": run["tool_calls_used"],
            "workspace_change_count": run["workspace_change_count"],
            "can_revert": run["can_revert"],
            "tools": list(latest_tools.values()),
            "events": [
                {
                    "type": event["event_type"],
                    "status": event["status"],
                    "title": event["title"],
                    "detail": event["detail"],
                }
                for event in events
                if event["event_type"]
                in {"awaiting_approval", "approval_resolved", "workspace_reverted"}
            ],
        }
        record["runs"].append(value)
        self.run_ids.append(run["id"])
        print(
            f"{label}: {run['status']} tools={run['tool_calls_used']} "
            f"model_calls={run['model_calls']} tokens={run['input_tokens']}/{run['output_tokens']}",
            flush=True,
        )
        self.save()

    @staticmethod
    def require(condition: bool, message: str, record: dict) -> None:
        record["assertions"].append({"passed": bool(condition), "message": message})
        if not condition:
            raise AssertionError(message)

    def run_chat(self, record, label, conversation_id, prompt, *, allow_stop=False):
        run = self.api.start_run(conversation_id, prompt)
        run, events = self.api.wait_run(
            run["id"], approval_handler=approve_internal_opaque
        )
        self.record_run(record, label, run, events)
        stopped = any(
            reason in (run["error"] or "")
            for reason in ("budget_exhausted", "round_limit")
        )
        accepted = run["status"] == "succeeded" or (
            allow_stop and run["status"] == "failed" and stopped
        )
        self.require(accepted, f"{label} 必须成功", record)
        return run, events

    def continue_long_task(self, record, label, conversation_id, run, events, prompt):
        attempts = [run]
        for number in range(1, 3):
            if run["status"] == "succeeded":
                break
            run, more_events = self.run_chat(
                record,
                f"{label}_continue_{number}",
                conversation_id,
                prompt,
                allow_stop=number == 1,
            )
            attempts.append(run)
            events += more_events
        return run, events, attempts

    def setup_profile(self, record: dict) -> None:
        self.profile, tested = self.api.remote_deepseek_profile()
        self.require(True, "存在启用且已配置密钥的 DeepSeek 远程模型", record)
        self.require(tested["ok"], "远程模型基础连接成功", record)
        self.require(tested["tools_supported"], "远程模型原生工具调用成功", record)
        self.result["profile"] = {
            key: self.profile[key]
            for key in ("id", "name", "provider", "base_url", "model", "context_window")
        }
        record["model_test"] = tested

    def cpp_pipeline(self, record: dict) -> None:
        root = self.workspace_root / "cpp-codec"
        create_cpp_project(root)
        project = self.api.create_project(root, "Acceptance C++ codec")
        self.projects.append(project)
        conversation = self.api.create_conversation(
            project["id"], self.profile["id"], "C++ codec"
        )
        source_run, events = self.run_chat(
            record, "cpp_codec", conversation["id"], CPP_TASK, allow_stop=True
        )
        run, events, _attempts = self.continue_long_task(
            record, "cpp_codec", conversation["id"], source_run, events, CPP_CONTINUE
        )
        names = [item["tool"]["tool_name"] for item in tool_events(events)]
        decoded = root / "build" / "decoded.bin"
        encoded = root / "build" / "encoded.bin"
        source = root / "samples" / "input.bin"
        self.require(decoded.is_file() and encoded.is_file(), "生成编解码产物", record)
        self.require(
            decoded.read_bytes() == source.read_bytes(),
            "解码结果与输入逐字节一致",
            record,
        )
        self.require(
            "apply_patch" in names and "shell" in names,
            "模型实际修改并执行项目",
            record,
        )
        self.require("git_diff" in names, "模型在结束前执行 diff 审查", record)
        changes = self.api.json("GET", f"/runs/{source_run['id']}/workspace-changes")
        self.require(source_run["can_revert"], "终态运行可回退源码", record)
        self.require(
            changes["metadata_change_count"] > 0, "build 产物仅记录元数据", record
        )
        final_source = (root / "src" / "codec.cpp").read_bytes()
        (root / "src" / "codec.cpp").write_bytes(
            final_source + b"\n// external conflict\n"
        )
        response = self.api.client.post(f"/runs/{source_run['id']}/workspace-revert")
        self.require(response.status_code == 409, "外部哈希冲突时拒绝整批回退", record)
        (root / "src" / "codec.cpp").write_bytes(final_source)
        record["artifacts"] = {
            "input_sha256": file_sha256(source),
            "encoded_sha256": file_sha256(encoded),
            "decoded_sha256": file_sha256(decoded),
            "size_bytes": source.stat().st_size,
        }

    def python_pipeline(self, record: dict) -> None:
        root = self.workspace_root / "python-inventory"
        create_python_project(root)
        project = self.api.create_project(root, "Acceptance Python inventory")
        self.projects.append(project)
        conversation = self.api.create_conversation(
            project["id"], self.profile["id"], "Python defects"
        )
        source_run, events = self.run_chat(
            record,
            "python_multifile",
            conversation["id"],
            PYTHON_TASK,
            allow_stop=True,
        )
        run, events, attempts = self.continue_long_task(
            record,
            "python_multifile",
            conversation["id"],
            source_run,
            events,
            PYTHON_CONTINUE,
        )
        completed = run_process([sys.executable, "-m", "pytest", "-q"], root)
        self.require(completed.returncode == 0, "独立复跑 Python 全量测试成功", record)
        changes = [
            self.api.json("GET", f"/runs/{item['id']}/workspace-changes")
            for item in attempts
        ]
        self.require(
            sum(item["source_change_count"] for item in changes) >= 2,
            "记录多文件源码修改",
            record,
        )
        reverted = [
            self.api.json("POST", f"/runs/{item['id']}/workspace-revert")
            for item in reversed(attempts)
            if item["can_revert"]
        ]
        self.require(bool(reverted), "真实 API 成功回退源码", record)
        baseline = run_process([sys.executable, "-m", "pytest", "-q"], root)
        self.require(baseline.returncode != 0, "回退后恢复初始失败状态", record)
        record["independent_test_output"] = completed.stdout[-2_000:]
        record["tool_names"] = [
            item["tool"]["tool_name"] for item in tool_events(events)
        ]

    def react_pipeline(self, record: dict) -> None:
        root = self.workspace_root / "react-cart"
        create_react_project(root, ROOT / "frontend" / "node_modules")
        project = self.api.create_project(root, "Acceptance React cart")
        self.projects.append(project)
        conversation = self.api.create_conversation(
            project["id"], self.profile["id"], "React cart"
        )
        run, events = self.run_chat(
            record,
            "react_typescript",
            conversation["id"],
            REACT_TASK,
            allow_stop=True,
        )
        run, events, _attempts = self.continue_long_task(
            record, "react_typescript", conversation["id"], run, events, REACT_CONTINUE
        )
        commands = [
            ["npm.cmd", "test"],
            ["npm.cmd", "run", "lint"],
            ["npm.cmd", "run", "build"],
            ["npm.cmd", "run", "e2e"],
        ]
        outputs = {}
        for command in commands:
            completed = run_process(command, root)
            outputs[" ".join(command)] = (completed.stdout + completed.stderr)[-3_000:]
            self.require(
                completed.returncode == 0, f"独立复跑 {' '.join(command)} 成功", record
            )
        names = [item["tool"]["tool_name"] for item in tool_events(events)]
        self.require(
            "apply_patch" in names and "git_diff" in names,
            "前端修改经过 diff 审查",
            record,
        )
        record["independent_outputs"] = outputs

    def _upload_document(self, kb_id: str, name: str, content: str) -> None:
        response = self.api.request(
            "POST",
            f"/knowledge-bases/{kb_id}/documents",
            files={"files": (name, content.encode("utf-8"), "text/markdown")},
            data={"relative_paths": name},
        )
        jobs = response.json()
        job_ids = {job["id"] for job in jobs}
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            listed = self.api.json("GET", "/jobs", params={"knowledge_base_id": kb_id})
            selected = [job for job in listed if job["id"] in job_ids]
            if selected and all(
                job["status"] in {"succeeded", "failed", "canceled"} for job in selected
            ):
                if any(job["status"] != "succeeded" for job in selected):
                    raise RuntimeError(f"知识库导入失败：{selected}")
                return
            time.sleep(0.5)
        raise TimeoutError("知识库资料导入超时")

    def rag_context_pipeline(self, record: dict) -> None:
        root = self.workspace_root / "rag-context"
        create_rag_project(root)
        project = self.api.create_project(root, "Acceptance RAG context")
        self.projects.append(project)
        suffix = datetime.now(timezone.utc).strftime("%H%M%S")
        ops = self.api.json(
            "POST", "/knowledge-bases", json={"name": f"Acceptance Ops {suffix}"}
        )
        compliance = self.api.json(
            "POST", "/knowledge-bases", json={"name": f"Acceptance Compliance {suffix}"}
        )
        self.knowledge_bases.extend([ops, compliance])
        self._upload_document(
            ops["id"],
            "operations.md",
            "# OPS-2026\nMaximum retry attempts: 4. Initial exponential delay: 250 ms. "
            "Every final report must name OPS-2026.",
        )
        self._upload_document(
            compliance["id"],
            "compliance.md",
            "# PRIV-30\nUser identifiers in audit logs must be SHA-256 hashed. "
            "Retention is 30 days and every entry requires an audit id.",
        )
        self.api.json(
            "PUT",
            f"/projects/{project['id']}/knowledge-bases",
            json={"knowledge_base_ids": [ops["id"], compliance["id"]]},
        )
        conversation = self.api.create_conversation(
            project["id"], self.profile["id"], "RAG and context"
        )
        references = [
            {"kind": "knowledge_base", "knowledge_base_id": ops["id"]},
            {"kind": "knowledge_base", "knowledge_base_id": compliance["id"]},
        ]
        run = self.api.start_run(
            conversation["id"],
            "检索两个已挂载知识库，并读取 src/policy.py。比较代码与 OPS-2026、PRIV-30 的明确差异，"
            "只分析不修改；每项结论必须引用对应资料或代码。",
            references=references,
        )
        final, events = self.api.wait_run(run["id"])
        self.record_run(record, "cross_kb_code_chat", final, events)
        self.require(
            final["status"] == "succeeded", "多知识库与代码结合聊天成功", record
        )

        canceled = self.api.start_run(
            conversation["id"],
            "必须调用 shell 且只运行 `Set-Content canceled.txt 'partial'; Start-Sleep -Seconds 45`。",
        )
        self.api.wait_for_shell_start(canceled["id"])
        self.api.wait_for_path(root / "canceled.txt")
        self.api.json("POST", f"/runs/{canceled['id']}/cancel")
        canceled_final, canceled_events = self.api.wait_run(canceled["id"], timeout=120)
        self.record_run(record, "canceled_mutation", canceled_final, canceled_events)
        self.require(canceled_final["status"] == "canceled", "Shell 运行可取消", record)
        self.require(canceled_final["can_revert"], "取消后的真实源码改动可回退", record)
        self.api.json("POST", f"/runs/{canceled['id']}/workspace-revert")
        self.require(
            not (root / "canceled.txt").exists(), "取消运行的改动已回退", record
        )

        restarted = self.api.json("POST", f"/runs/{canceled['id']}/restart")
        self.require(
            restarted["retry_of_run_id"] == canceled["id"],
            "重跑创建新运行并关联旧尝试",
            record,
        )
        self.api.wait_for_shell_start(restarted["id"])
        self.api.wait_for_path(root / "canceled.txt")
        self.api.json("POST", f"/runs/{restarted['id']}/cancel")
        restarted_final, restarted_events = self.api.wait_run(
            restarted["id"], timeout=120
        )
        self.record_run(record, "explicit_restart", restarted_final, restarted_events)
        if restarted_final["can_revert"]:
            self.api.json("POST", f"/runs/{restarted['id']}/workspace-revert")

        continued, _continued_events = self.run_chat(
            record,
            "continue_after_canceled_run",
            conversation["id"],
            "继续上一轮：不要再次等待或修改文件。说明上一轮为何中止，并读取 README.md 后给出下一步。",
        )
        self.require(
            continued["status"] == "succeeded", "普通继续可读取失败轮次摘要", record
        )
        compacted = self.api.json(
            "POST", f"/conversations/{conversation['id']}/compact"
        )
        self.require(
            compacted["status"] in {"compacted", "refreshed", "not_needed"},
            "上下文维护完成",
            record,
        )
        record["memory"] = self.api.json(
            "GET", f"/conversations/{conversation['id']}/memory"
        )

        research = self.api.start_run(
            conversation["id"],
            "深度研究代码实现与 OPS-2026、PRIV-30 的合规差距，分别收集两条独立资料路径和代码证据，"
            "比较风险、修复优先级与验证方法。只读，不修改和执行代码。",
            mode="deep_research",
            references=references,
            max_tool_calls=20,
        )
        research_final, research_events = self.api.wait_run(
            research["id"], timeout=1_200
        )
        self.record_run(
            record, "deep_research_read_only", research_final, research_events
        )
        self.require(
            research_final["status"] == "succeeded",
            "代码与双知识库深度研究成功",
            record,
        )
        research_tools = {
            item["tool"]["tool_name"] for item in tool_events(research_events)
        }
        self.require(
            not research_tools.intersection({"shell", "apply_patch"}),
            "Deep Research 保持只读隔离",
            record,
        )

    def run(self) -> int:
        try:
            self.stage("remote_model_preflight", self.setup_profile)
            if not self.profile:
                return 1
            self.stage("cpp_cmake_codec", self.cpp_pipeline)
            self.stage("python_multifile_repair", self.python_pipeline)
            self.stage("react_typescript", self.react_pipeline)
            self.stage("shell_approval_recovery", self.approval_pipeline)
            self.stage("rag_context_research", self.rag_context_pipeline)
            preserve_run_artifacts(ROOT, self.output_dir, self.run_ids)
        finally:
            self.result["cleanup"] = cleanup_acceptance_resources(
                self.api,
                self.projects,
                self.knowledge_bases,
                self.workspace_root,
            )
            self.api.close()
            self.result["finished_at"] = datetime.now(timezone.utc).isoformat()
            self.save()
            print(f"验收记录：{self.output_dir / 'result.json'}", flush=True)
        return (
            0
            if all(stage["status"] == "passed" for stage in self.result["stages"])
            else 1
        )


if __name__ == "__main__":
    raise SystemExit(FullChainAcceptance().run())
