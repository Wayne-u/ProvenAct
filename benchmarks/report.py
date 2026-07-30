from __future__ import annotations

import statistics
from collections import defaultdict

from .runtime import RunStore, write_json


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 4) if values else None


def _group_scores(results: list[dict], field: str) -> dict[str, dict]:
    grouped: dict[str, list[float]] = defaultdict(list)
    for result in results:
        key = str(result.get(field) or "uncategorized")
        grouped[key].append(float(result["score"]))
    return {
        key: {"score": _mean(values), "case_count": len(values)}
        for key, values in sorted(grouped.items())
    }


def build_report(store: RunStore, manifest: dict) -> dict:
    harness = store.case_results("harness_bench")
    octo = store.case_results("octobench")
    bfcl = store.case_results("bfcl_v4")
    completed = {
        "harness_bench": len(harness),
        "octobench": len(octo),
        "bfcl_v4": len(bfcl),
    }
    report = {
        "run_id": store.root.name,
        "suite": manifest["suite"],
        "profiles": manifest["profiles"],
        "thinking": manifest["thinking"],
        "source_commits": manifest["source_commits"],
        "completed_cases": completed,
        "scores": {
            "harness_bench": {
                "outcome_score": _mean(
                    [float(item["score"]) for item in harness]
                ),
                "tool_error_rate": (
                    round(
                        sum(item.get("tool_errors", 0) for item in harness)
                        / max(
                            1, sum(item.get("tool_calls", 0) for item in harness)
                        ),
                        4,
                    )
                    if harness
                    else None
                ),
                "by_tag": _tag_scores(harness),
            },
            "octobench": {
                "checklist_score": _mean(
                    [float(item["score"]) for item in octo]
                ),
                "binary_pass_rate": _mean(
                    [float(item["binary_score"]) for item in octo]
                ),
                "by_category": _group_scores(octo, "category"),
                "by_conflict_type": _group_scores(
                    [item for item in octo if item.get("conflict_type")],
                    "conflict_type",
                ),
            },
            "bfcl_v4": {
                "accuracy": _mean([float(item["score"]) for item in bfcl]),
                "by_category": _group_scores(bfcl, "category"),
            },
        },
        "comparability": {
            "harness_bench": (
                "官方任务、fixtures、hooks 与程序化 oracle；通过 LocalRAG API 适配，"
                "报告 outcome score，不冒充官方 proxy process score。"
            ),
            "octobench": (
                "官方用例与 checklist；OCI 工作区抽取后由 Windows/PowerShell harness "
                "执行，分数只用于本项目纵向比较。"
            ),
            "bfcl_v4": (
                "官方 V4 数据、生成流程和 scorer 的固定子集；FC 类别使用原生工具调用，"
                "format sensitivity 按官方要求使用 prompting mode。"
            ),
        },
    }
    write_json(store.root / "summary.json", report)
    (store.root / "summary.md").write_text(_markdown(report), encoding="utf-8")
    return report


def _tag_scores(results: list[dict]) -> dict[str, dict]:
    tagged: dict[str, list[float]] = defaultdict(list)
    for result in results:
        for tag in result.get("tags", []):
            tagged[tag].append(float(result["score"]))
    return {
        tag: {"score": _mean(values), "case_count": len(values)}
        for tag, values in sorted(tagged.items())
    }


def _score(value) -> str:
    return "N/A" if value is None else f"{value:.4f}"


def _markdown(report: dict) -> str:
    scores = report["scores"]
    lines = [
        f"# Harness evaluation: {report['run_id']}",
        "",
        f"- Suite: `{report['suite']}`",
        f"- Target profile: `{report['profiles']['target']['id']}`",
        (
            f"- Judge profile: "
            f"`{report['profiles']['judge']['id'] if report['profiles']['judge'] else 'not used'}`"
        ),
        (
            "- Target thinking: "
            f"`{report['thinking']['target']['requested']}` → "
            f"`{report['thinking']['target'].get('effective_reasoning_effort', 'unknown')}`"
        ),
        (
            "- Judge thinking: "
            f"`{report['thinking']['judge']['requested']}` → "
            f"`{report['thinking']['judge'].get('effective_reasoning_effort', 'unknown')}`"
        ),
        "",
        "| Benchmark | Primary score | Cases |",
        "| --- | ---: | ---: |",
        (
            f"| Harness-Bench outcome | "
            f"{_score(scores['harness_bench']['outcome_score'])} | "
            f"{report['completed_cases']['harness_bench']} |"
        ),
        (
            f"| OctoBench checklist | "
            f"{_score(scores['octobench']['checklist_score'])} | "
            f"{report['completed_cases']['octobench']} |"
        ),
        (
            f"| BFCL V4 subset | {_score(scores['bfcl_v4']['accuracy'])} | "
            f"{report['completed_cases']['bfcl_v4']} |"
        ),
        "",
        "## Measurement boundary",
        "",
    ]
    for benchmark, note in report["comparability"].items():
        lines.append(f"- `{benchmark}`: {note}")
    lines.append("")
    return "\n".join(lines)
