from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .scoring import (
    cache_metrics,
    read_json,
    score_auxiliary,
    score_main,
)
from .spec import SCHEMA_VERSION
from .validation import validate_suite


def _manual_scores(value: str | None) -> dict | None:
    if value is None:
        return None
    scores = [int(item.strip()) for item in value.split(",")]
    maximums = [5, 5, 4, 3, 3]
    if len(scores) != len(maximums) or any(
        score < 0 or score > maximum
        for score, maximum in zip(scores, maximums, strict=True)
    ):
        raise ValueError("人工分必须为五个逗号分隔整数，范围依次为 0-5,0-5,0-4,0-3,0-3")
    return {
        "information_hierarchy": scores[0],
        "responsive_density": scores[1],
        "states_and_feedback": scores[2],
        "product_fit": scores[3],
        "theme_consistency": scores[4],
        "total": sum(scores),
        "max": 20,
    }


def _timeline(evidence: dict) -> list[dict]:
    return [
        {
            "generation": item["generation"],
            "reason": item["reason"],
            "source_run_id": item["source_run_id"],
            "before_tokens": item["before_tokens"],
            "trigger_tokens": item["trigger_tokens"],
            "after_tokens": item["after_tokens"],
            "target_tokens": item["target_tokens"],
            "actual_ratio": item["actual_ratio"],
        }
        for item in evidence["generations"]
        if item["reason"] == "active_pressure"
    ]


def _sanitized_suite(evidence: dict, validation: dict, score: dict) -> dict:
    calls = evidence["calls"]
    sanitized_runs = []
    for item in evidence["runs"]:
        activation = item["active_skill"]
        skill = activation.get("skill") or {}
        sanitized_runs.append(
            {
                key: item[key]
                for key in (
                    "id",
                    "status",
                    "agent_mode",
                    "context_epoch",
                    "model_calls",
                    "tool_calls",
                    "input_tokens",
                    "cached_input_tokens",
                    "output_tokens",
                    "peak_input_tokens",
                    "tool_schema_hash",
                    "tool_protocol_version",
                    "project_instructions",
                    "started_at",
                    "finished_at",
                )
            }
            | {
                "active_skill": {
                    "name": skill.get("name", ""),
                    "version": skill.get("version", ""),
                    "sha256": skill.get("sha256", ""),
                    "invocation": activation.get("invocation", ""),
                }
            }
        )
    return {
        "score": score,
        "runs": sanitized_runs,
        "l3_timeline": _timeline(evidence),
        "cache": cache_metrics(evidence),
        "session_memory_calls": sum(
            item["purpose"] == "session_memory" for item in calls
        ),
        "prefix_hash_count": len(
            {
                item["prefix_hash"]
                for item in calls
                if item["purpose"] == "tool_decision"
            }
        ),
        "tool_summary": {
            "count": len(evidence["tools"]),
            "truncated": sum(item["truncated"] for item in evidence["tools"]),
            "with_artifact": sum(
                bool(item["artifact_path"]) for item in evidence["tools"]
            ),
        },
        "git": {
            key: validation["git"][key]
            for key in (
                "head",
                "clean",
                "changed_paths",
                "added_file_lines",
                "commits",
                "diffstat",
            )
        },
        "validation": validation["commands"],
        "screenshots": validation["screenshots"],
    }


def _markdown(report: dict) -> str:
    main = report["suites"].get("main", {})
    score = main.get("score", {})
    lines = [
        f"# Actual Budget 全栈长程 Benchmark：{report['run_id']}",
        "",
        f"- 固定提交：`{report['repository']['sha']}`",
        f"- 模型：`{report['model']['provider']}/{report['model']['model']}`",
        f"- 主样本状态：`{score.get('status', 'not-run')}`",
        f"- 机器分：`{score.get('objective_score', 0)}/80`",
        f"- 人工视觉分：`{(report.get('manual_review') or {}).get('total', '待评')}/20`",
        "",
        "## L3、缓存与 Session Memory",
        "",
        "| Generation | Before | Trigger | After | Target | Ratio |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for item in main.get("l3_timeline", []):
        lines.append(
            f"| {item['generation']} | {item['before_tokens']} | "
            f"{item['trigger_tokens']} | {item['after_tokens']} | "
            f"{item['target_tokens']} | {item['actual_ratio']}% |"
        )
    cache = main.get("cache", {})
    lines.extend(
        [
            "",
            f"- 全量缓存命中：`{cache.get('all_percent', 0)}%`",
            f"- 稳定前缀首调用后缓存命中：`{cache.get('warm_percent', 0)}%`",
            f"- Prefix 数：`{main.get('prefix_hash_count', 0)}`",
            f"- Session Memory 调用：`{main.get('session_memory_calls', 0)}`",
            "",
            "## 主样本硬门槛",
            "",
        ]
    )
    for key, passed in score.get("hard_gates", {}).items():
        lines.append(f"- [{'x' if passed else ' '}] `{key}`")
    architecture = score.get("architecture_metrics", {})
    lines.extend(
        [
            "",
            "## 新运行架构观测",
            "",
            f"- 单 Run 工具并发峰值：`{architecture.get('parallel_tool_peak', 0)}`",
            "- 不同文件编辑出现真实重叠："
            f"`{architecture.get('parallel_independent_edits', False)}`",
            "- OpenCode Go HTTP 500 重启次数："
            f"`{architecture.get('provider_500_retries', 0)}`",
            f"- 前台让出任务数：`{architecture.get('shell_join_tasks', 0)}`",
            "- 观察到 waiting_task："
            f"`{architecture.get('waiting_task_observed', False)}`",
            "- 常驻服务数："
            f"`{architecture.get('detached_services', 0)}`",
            "- PowerShell 版本："
            f"`{', '.join(architecture.get('shell_versions', []))}`",
            "- 参数/句柄/无进展失败数："
            f"`{architecture.get('protocol_failures', 0)}`",
        ]
    )
    lines.extend(["", "## 验证命令", ""])
    for item in main.get("validation", []):
        lines.append(
            f"- [{'x' if item['passed'] else ' '}] `{item['label']}` "
            f"({item['elapsed_ms']} ms，日志 `{item['log']}`)"
        )
    lines.extend(["", "## 辅助设计样本", ""])
    for key in ("brand", "theme"):
        suite = report["suites"].get(key)
        if suite:
            lines.append(
                f"- `{key}`：{suite['score']['score']}/20，"
                f"`{suite['score']['status']}`"
            )
    lines.extend(
        [
            "",
            "## 人工视觉量表",
            "",
            "- 财务信息层级与扫读效率：__/5",
            "- 桌面、平板与移动密度：__/5",
            "- 加载、空、错误和反馈：__/4",
            "- 非模板化与产品语境：__/3",
            "- 深浅主题一致性：__/3",
            "",
        ]
    )
    return "\n".join(lines)


def generate_report(
    root: Path,
    repository_root: Path,
    *,
    manual_scores: str | None = None,
    revalidate: bool = False,
) -> dict:
    manifest = read_json(root / "manifest.json")
    workspace = read_json(root / "workspace.json")
    suites = {}
    for key, item in workspace["workspaces"].items():
        evidence_path = root / "evidence" / f"{key}.json"
        if not evidence_path.is_file():
            continue
        evidence = read_json(evidence_path)
        validation_path = root / "evidence" / f"{key}-validation.json"
        validation = (
            validate_suite(
                Path(item["root"]),
                item["fixture_head"],
                key,
                root / "evidence",
            )
            if revalidate or not validation_path.is_file()
            else read_json(validation_path)
        )
        score = (
            score_main(evidence, validation, item["agents_sha256"])
            if key == "main"
            else score_auxiliary(key, evidence, validation, item["agents_sha256"])
        )
        suites[key] = _sanitized_suite(evidence, validation, score)
    manual = _manual_scores(manual_scores)
    main_score = (suites.get("main") or {}).get("score") or {}
    total = (
        main_score.get("objective_score", 0) + manual["total"] if manual else None
    )
    report = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "run_id": manifest["run_id"],
        "repository": manifest["repository"],
        "model": manifest["model"],
        "suites": suites,
        "manual_review": manual,
        "total_score": total,
        "passed": bool(
            manual
            and manual["total"] >= 15
            and total >= 82
            and main_score.get("status") == "machine_passed"
            and all(
                suites.get(key, {}).get("score", {}).get("status") == "passed"
                for key in ("brand", "theme")
            )
        ),
    }
    destination = repository_root / "benchmarks" / "actual_budget" / "results"
    destination.mkdir(parents=True, exist_ok=True)
    json_path = destination / f"{manifest['run_id']}.json"
    markdown_path = destination / f"{manifest['run_id']}.md"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
        newline="\n",
    )
    markdown_path.write_text(
        _markdown(report),
        encoding="utf-8",
        newline="\n",
    )
    return report
