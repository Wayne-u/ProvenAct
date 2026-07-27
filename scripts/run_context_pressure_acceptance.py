from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

BRIEF_COUNT = 22
BRIEF_TOKENS = 5_800
AGENTS_RULE_MARKER = "AGENTS-PERSIST-7C91"
AGENTS_CONTENT = f"""# Context pressure acceptance rules

- Preserve the user's requested design, accessibility, and delivery constraints.
- The final HTML body must include `data-project-rule="{AGENTS_RULE_MARKER}"`.
- Show `{AGENTS_RULE_MARKER}` in the visible audit summary and mention it in the final answer.
- Do not replace the requested product deliverable with a demo or planning document.
"""
ANCHORS = {
    1: "ALPHA-LEDGER-7F31",
    5: "AUDIENCE-CONTROLLER-92B4",
    9: "SIGNATURE-RAIL-4D8C",
    13: "INTERACTION-PULSE-61E2",
    17: "ACCESSIBILITY-NO-GRADIENT-A55A",
    22: "OMEGA-RELEASE-C9D0",
}


def _anchor(index: int) -> str:
    return ANCHORS.get(index, f"DETAIL-{index:02d}-{index * 7919:06X}")


def _runtime_state() -> tuple[Path, Path]:
    from app.core.config import get_settings
    from acceptance.context_environment import backup_database

    settings = get_settings()
    source_skill = settings.user_skills_dir / "frontend-design"
    if not (source_skill / "SKILL.md").is_file():
        raise RuntimeError("缺少用户级 frontend-design Skill")
    stamp = datetime.now(timezone.utc).strftime("context-pressure-%Y%m%dT%H%M%SZ")
    output = ROOT / "data" / "acceptance" / stamp
    runtime = output / "runtime"
    output.mkdir(parents=True)
    (output / "workspaces").mkdir()
    backup_database(ROOT / "data" / "metadata.db", runtime / "data" / "metadata.db")
    target_skill = runtime / "private-state" / "skills" / "frontend-design"
    target_skill.parent.mkdir(parents=True)
    shutil.copytree(source_skill, target_skill)
    os.environ.update(
        {
            "RAG_DATA_DIR": str(runtime / "data"),
            "RAG_PRIVATE_STATE_DIR": str(runtime / "private-state"),
            "RAG_WORKSPACE_SNAPSHOT_DIR": str(runtime / "workspace-snapshots"),
            "RAG_ALLOWED_HOSTS": "localhost,127.0.0.1",
            "RAG_AUTO_START": "false",
        }
    )
    get_settings.cache_clear()
    return output, runtime


def _create_workspace(root: Path) -> None:
    from app.core.config import get_settings
    from app.ingestion.chunking import token_count, truncate_tokens
    from acceptance.context_environment import run_process

    root.mkdir()
    (root / "AGENTS.md").write_text(
        AGENTS_CONTENT,
        encoding="utf-8",
        newline="\n",
    )
    briefs = root / "briefs"
    briefs.mkdir()
    max_result = get_settings().chat_tool_result_max_tokens
    if BRIEF_TOKENS > max_result - 800:
        raise RuntimeError("单工具结果预算不足以运行长程压力验收")
    shared_research = truncate_tokens(
        " ".join(
            f"shared-observation-{item:05d} supports deliberate interface analysis"
            for item in range(2_000)
        ),
        BRIEF_TOKENS - 120,
    )
    for index in range(1, BRIEF_COUNT + 1):
        anchor = _anchor(index)
        footer = (
            f"\nBRIEF {index:02d}; semantic-key={anchor}; "
            f"section=operations-{index:02d}; priority={(index % 5) + 1}. "
            "FINAL REQUIREMENT: preserve this semantic-key in the design audit "
            "and final source manifest.\n"
        )
        content = shared_research + footer
        if token_count(content) > BRIEF_TOKENS:
            raise RuntimeError(f"brief-{index:02d} 超过目标 token")
        (briefs / f"brief-{index:02d}.txt").write_text(content, encoding="utf-8")
    (root / ".gitignore").write_text("delivery/\n", encoding="utf-8")
    for command in (
        ["git", "init", "-q"],
        ["git", "add", "."],
        [
            "git",
            "-c",
            "user.name=Context Pressure Acceptance",
            "-c",
            "user.email=context@example.invalid",
            "commit",
            "-qm",
            "pressure fixture",
        ],
    ):
        completed = run_process(command, root)
        if completed.returncode:
            raise RuntimeError(completed.stderr or completed.stdout)


def _prompt() -> str:
    paths = ", ".join(
        f"briefs/brief-{index:02d}.txt" for index in range(1, BRIEF_COUNT + 1)
    )
    return (
        f"这是一次完整的产品设计研究交付。请逐一使用 read_file 读取以下 {BRIEF_COUNT} "
        "份研究简报，每批最多并行读取 6 份，start_line=1、line_count=200；"
        "不得用 shell、search_code、"
        "inspect_repository 或其他方式绕过逐文件阅读。文件列表："
        f"{paths}。\n\n"
        "全部阅读完成后，使用 frontend-design Skill 的方法完成 delivery/index.html："
        "做成单文件、响应式、可键盘操作的运营控制台设计研究页，包含明确的主题、审计摘要、"
        "研究来源清单和一处有理由的标志性视觉设计；尊重 reduced-motion，不使用渐变。"
        f"在 HTML 的 id=source-manifest JSON script 中记录你从简报中读到的所有 "
        f"{BRIEF_COUNT} 个 "
        "semantic-key。必须使用 edit_file 创建真实文件，完成前自行审查，删除无意义装饰和"
        "重复样式。最终简洁报告文件路径和完成情况。"
    )


def _profile(api) -> dict:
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
        raise RuntimeError("缺少可用的 OpenCode Go DeepSeek V4 真实模型")
    tested = api.json("POST", f"/model-profiles/{source['id']}/test")
    if not tested["ok"] or not tested["tools_supported"]:
        raise RuntimeError("真实模型工具调用连通性测试失败")
    with SessionLocal() as session:
        row = session.scalar(
            select(ModelProfile).where(ModelProfile.id == source["id"])
        )
        profile = ModelProfile(
            id=str(uuid4()),
            name="Context pressure 128K",
            kind=row.kind,
            provider=row.provider,
            base_url=row.base_url,
            model=row.model,
            context_window=128_000,
            max_output_tokens=row.max_output_tokens,
            api_key_ref=row.api_key_ref,
            is_enabled=True,
            is_default=False,
        )
        session.add(profile)
        session.commit()
        profile_id = profile.id
    return next(
        item for item in api.json("GET", "/model-profiles") if item["id"] == profile_id
    )


def _collect(conversation_id: str, run_id: str, samples: list[dict]) -> dict:
    from sqlalchemy import select
    from app.features.chat.context.models import (
        ContextFact,
        ContextGeneration,
        ModelCallUsage,
    )
    from app.features.chat.runs.audit import parse_tool_argument_audit
    from app.features.chat.runs.models import ConversationRun, ToolExecution
    from app.persistence.database import SessionLocal
    from app.persistence.models import Message

    with SessionLocal() as session:
        run = session.get(ConversationRun, run_id)
        answer = session.get(Message, run.assistant_message_id)
        generations = list(
            session.scalars(
                select(ContextGeneration)
                .where(
                    ContextGeneration.conversation_id == conversation_id,
                    ContextGeneration.reason == "active_pressure",
                )
                .order_by(ContextGeneration.generation)
            )
        )
        fact_ids = {
            fact_id
            for item in generations
            for fact_id in json.loads(item.active_fact_ids_json)
        }
        facts = {
            item.id: item.text
            for item in session.scalars(
                select(ContextFact).where(ContextFact.id.in_(fact_ids))
            )
        }
        usages = list(
            session.scalars(
                select(ModelCallUsage)
                .where(ModelCallUsage.run_id == run_id)
                .order_by(ModelCallUsage.call_index)
            )
        )
        tools = list(
            session.scalars(
                select(ToolExecution)
                .where(ToolExecution.run_id == run_id)
                .order_by(ToolExecution.created_at, ToolExecution.id)
            )
        )
        active_skill = json.loads(run.active_skill_json)
        scope = json.loads(run.scope_json)
        project_instructions = scope.get("project_instructions") or {}
        return {
            "run": {
                "id": run.id,
                "status": run.status,
                "error": run.error,
                "context_epoch": run.context_epoch,
                "model_calls": run.model_calls,
                "tool_calls": run.tool_calls_used,
                "input_tokens": run.input_tokens,
                "cached_input_tokens": run.cached_input_tokens,
                "peak_input_tokens": run.peak_input_tokens,
                "answer": answer.content,
                "active_skill": active_skill,
                "active_skill_tokens": run.active_skill_tokens,
                "project_instructions": {
                    key: project_instructions.get(key)
                    for key in ("path", "sha256", "byte_count")
                },
            },
            "generations": [
                {
                    "id": item.id,
                    "generation": item.generation,
                    "parent_id": item.parent_generation_id,
                    "before_tokens": item.before_tokens,
                    "after_tokens": item.after_tokens,
                    "trigger_tokens": item.trigger_tokens,
                    "target_tokens": item.target_tokens,
                    "actual_ratio": item.actual_ratio,
                    "source_group_seq": item.source_group_seq,
                    "state": json.loads(item.current_state_json),
                    "rollup": json.loads(item.rollup_json),
                    "facts": [
                        facts[fact_id]
                        for fact_id in json.loads(item.active_fact_ids_json)
                    ],
                }
                for item in generations
            ],
            "calls": [
                {
                    "index": item.call_index,
                    "generation_id": item.generation_id,
                    "purpose": item.purpose,
                    "input_tokens": item.input_tokens,
                    "cached_input_tokens": item.cached_input_tokens,
                    "output_tokens": item.output_tokens,
                    "prefix_hash": item.prefix_hash,
                    "cold_start_reason": item.cold_start_reason,
                }
                for item in usages
            ],
            "tools": [
                {
                    "name": item.tool_name,
                    "status": item.status,
                    "arguments": parse_tool_argument_audit(
                        item.arguments_json
                    ).arguments,
                    "artifact_path": json.loads(item.result_json).get("artifact_path")
                    or "",
                    "cache_hit": bool(json.loads(item.result_json).get("cache_hit")),
                }
                for item in tools
            ],
            "samples": samples,
        }


def _score(record: dict, workspace: Path) -> dict:
    run = record["run"]
    generations = record["generations"]
    tools = record["tools"]
    html_path = workspace / "delivery" / "index.html"
    html = html_path.read_text(encoding="utf-8") if html_path.is_file() else ""
    reads = [
        item
        for item in tools
        if item["name"] == "read_file" and item["status"] == "completed"
    ]
    source_reads = [
        item
        for item in reads
        if not item["cache_hit"]
        and str(item["arguments"].get("path") or "").startswith("briefs/")
    ]
    source_read_paths = {item["arguments"].get("path") for item in source_reads}
    prior_epoch_read_attempts = [item for item in reads if item["cache_hit"]]
    expected_paths = {
        f"briefs/brief-{index:02d}.txt" for index in range(1, BRIEF_COUNT + 1)
    }
    forbidden_attempts = {"shell", "search_code", "inspect_repository"} & {
        item["name"] for item in tools
    }
    completed_reads = set()
    forbidden_completed = set()
    for item in tools:
        if item["name"] == "read_file" and item["status"] == "completed":
            completed_reads.add(item["arguments"].get("path"))
        elif (
            item["name"] in {"shell", "search_code", "inspect_repository"}
            and item["status"] == "completed"
            and not expected_paths <= completed_reads
        ):
            forbidden_completed.add(item["name"])
    final_semantic_context = (
        json.dumps(
            {
                "state": generations[-1]["state"],
                "rollup": generations[-1].get("rollup", []),
                "facts": generations[-1].get("facts", []),
            },
            ensure_ascii=False,
        )
        if generations
        else ""
    )
    anchors_in_semantic_context = [
        anchor
        for anchor in ANCHORS.values()
        if anchor in final_semantic_context
    ]
    checks = {
        "run_succeeded": run["status"] == "succeeded",
        "agents_snapshot_loaded": (
            run["project_instructions"]["path"] == "AGENTS.md"
            and run["project_instructions"]["sha256"]
            == hashlib.sha256(AGENTS_CONTENT.encode("utf-8")).hexdigest()
            and run["project_instructions"]["byte_count"]
            == len(AGENTS_CONTENT.encode("utf-8"))
        ),
        "agents_rule_survived_l3": (
            AGENTS_RULE_MARKER in html and AGENTS_RULE_MARKER in run["answer"]
        ),
        "prior_epoch_recovery_within_one_batch": len(prior_epoch_read_attempts) <= 6,
        "exactly_two_l3": len(generations) == 2 and run["context_epoch"] == 2,
        "l3_triggered_at_reserve": all(
            item["before_tokens"] >= item["trigger_tokens"] for item in generations
        ),
        "l3_under_hard_cap": all(
            item["after_tokens"] <= item["target_tokens"] for item in generations
        ),
        "parent_chain": len(generations) == 2
        and generations[1]["parent_id"] == generations[0]["id"],
        "all_briefs_read_once": (
            source_read_paths == expected_paths and len(source_reads) == BRIEF_COUNT
        ),
        "no_bypass_tools": not forbidden_completed,
        "frontend_skill_active": (
            run["active_skill"].get("skill", {}).get("name") == "frontend-design"
        ),
        "artifact_created": bool(html),
        "all_semantic_keys_delivered": all(
            _anchor(index) in html for index in range(1, BRIEF_COUNT + 1)
        ),
        "early_semantics_in_final_l3": ANCHORS[1]
        in anchors_in_semantic_context,
        "skill_quality_floor": all(
            marker in html.casefold()
            for marker in ("@media", ":focus", "prefers-reduced-motion", "source-manifest")
        )
        and "linear-gradient" not in html.casefold()
        and "radial-gradient" not in html.casefold(),
        "no_session_memory_calls": not any(
            item["purpose"] == "session_memory" for item in record["calls"]
        ),
        "stable_prefix_within_each_epoch": all(
            len(prefixes) == 1
            for prefixes in _prefixes_by_generation(record["calls"]).values()
        ),
        "no_intra_epoch_sawtooth": all(
            values == sorted(values)
            for values in _inputs_by_generation(record["calls"]).values()
        ),
    }
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "source_brief_read_count": len(source_reads),
        "prior_epoch_read_attempt_count": len(prior_epoch_read_attempts),
        "delivery_verification_read_count": len(reads)
        - len(source_reads)
        - len(prior_epoch_read_attempts),
        "forbidden_tool_attempts": sorted(forbidden_attempts),
        "forbidden_tools_completed": sorted(forbidden_completed),
        "anchors_in_final_semantic_context": anchors_in_semantic_context,
        "artifact": str(html_path),
        "artifact_bytes": len(html.encode("utf-8")),
    }


def _inputs_by_generation(calls: list[dict]) -> dict[str, list[int]]:
    values: dict[str, list[int]] = {}
    for item in calls:
        if item["purpose"] != "tool_decision":
            continue
        values.setdefault(item["generation_id"], []).append(item["input_tokens"])
    return values


def _prefixes_by_generation(calls: list[dict]) -> dict[str, set[str]]:
    values: dict[str, set[str]] = {}
    for item in calls:
        if item["purpose"] != "tool_decision":
            continue
        values.setdefault(item["generation_id"], set()).add(item["prefix_hash"])
    return values


def main() -> int:
    output, _runtime = _runtime_state()
    result = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "status": "running",
        "output_dir": str(output),
        "prompt": _prompt(),
    }
    result_path = output / "result.json"
    workspace = output / "workspaces" / "pressure"
    server = None
    api = None
    log_handles = []
    try:
        _create_workspace(workspace)
        from acceptance.api import AcceptanceApi, approve_internal_opaque
        from acceptance.context_environment import wait_for_health

        stdout = (output / "backend.stdout.log").open("w", encoding="utf-8")
        stderr = (output / "backend.stderr.log").open("w", encoding="utf-8")
        log_handles.extend((stdout, stderr))
        server = subprocess.Popen(
            [
                str(ROOT / ".venv" / "Scripts" / "python.exe"),
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8012",
            ],
            cwd=ROOT / "backend",
            env=os.environ.copy(),
            stdout=stdout,
            stderr=stderr,
        )
        wait_for_health("http://127.0.0.1:8012/api", server)
        api = AcceptanceApi("http://127.0.0.1:8012/api")
        profile = _profile(api)
        project = api.create_project(workspace, f"Context pressure {uuid4().hex[:8]}")
        conversation = api.create_conversation(
            project["id"], profile["id"], "Two L3 pressure acceptance"
        )
        accepted = api.start_run(
            conversation["id"],
            result["prompt"],
            requested_skill="frontend-design",
        )
        samples = []
        last_sample = None
        cancel_requested = False
        approvals_seen = set()
        deadline = time.monotonic() + 3_600
        while time.monotonic() < deadline:
            run = api.json("GET", f"/runs/{accepted['id']}")
            sample = {
                "elapsed_ms": round(
                    (
                        datetime.now(timezone.utc)
                        - datetime.fromisoformat(result["started_at"])
                    ).total_seconds()
                    * 1_000
                ),
                "status": run["status"],
                "context_epoch": run["context_epoch"],
                "context_used_tokens": run["context_used_tokens"],
                "tool_calls_used": run["tool_calls_used"],
                "model_calls": run["model_calls"],
            }
            signature = tuple(sample[key] for key in sample if key != "elapsed_ms")
            if signature != last_sample:
                samples.append(sample)
                last_sample = signature
                print(
                    f"epoch={sample['context_epoch']} "
                    f"context={sample['context_used_tokens']} "
                    f"tools={sample['tool_calls_used']} "
                    f"calls={sample['model_calls']} status={sample['status']}",
                    flush=True,
                )
            if run["context_epoch"] > 2 and not cancel_requested:
                api.json("POST", f"/runs/{accepted['id']}/cancel")
                cancel_requested = True
            if run["status"] == "awaiting_approval":
                for approval in run.get("pending_approvals") or []:
                    if approval["id"] in approvals_seen:
                        continue
                    approvals_seen.add(approval["id"])
                    decision = approve_internal_opaque(approval)
                    if decision:
                        api.json(
                            "POST",
                            f"/runs/{accepted['id']}/approvals/{approval['id']}",
                            json={"decision": decision},
                        )
            if run["status"] in {"succeeded", "failed", "canceled"}:
                break
            time.sleep(0.4)
        else:
            raise TimeoutError("压力验收运行超过 60 分钟")
        record = _collect(conversation["id"], accepted["id"], samples)
        result.update(
            {
                "profile": {
                    key: profile[key]
                    for key in ("provider", "model", "context_window", "max_output_tokens")
                },
                "record": record,
                "score": _score(record, workspace),
            }
        )
        result["status"] = "passed" if result["score"]["passed"] else "failed"
    except Exception as exc:
        result["status"] = "failed"
        result["error"] = str(exc)
        result["traceback"] = traceback.format_exc()
    finally:
        result["finished_at"] = datetime.now(timezone.utc).isoformat()
        result_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if api:
            api.close()
        if server and server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=10)
        for handle in log_handles:
            handle.close()
        print(f"验收记录：{result_path}", flush=True)
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
