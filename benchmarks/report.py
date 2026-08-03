from __future__ import annotations

import statistics
from collections import defaultdict

from .runtime import RunStore, write_json


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 4) if values else None


def _tag_scores(results: list[dict]) -> dict[str, dict]:
    tagged: dict[str, list[float]] = defaultdict(list)
    for result in results:
        for tag in result.get("tags", []):
            tagged[tag].append(float(result["score"]))
    return {
        tag: {"score": _mean(values), "case_count": len(values)}
        for tag, values in sorted(tagged.items())
    }


def _score_bands(results: list[dict]) -> dict[str, int]:
    bands = {"1.0": 0, "0.8-0.99": 0, "0.5-0.79": 0, "0.01-0.49": 0, "0": 0}
    for result in results:
        score = float(result["score"])
        if score == 1:
            bands["1.0"] += 1
        elif score >= 0.8:
            bands["0.8-0.99"] += 1
        elif score >= 0.5:
            bands["0.5-0.79"] += 1
        elif score > 0:
            bands["0.01-0.49"] += 1
        else:
            bands["0"] += 1
    return bands


def _tool_error_breakdown(results: list[dict]) -> tuple[dict[str, int], dict[str, int]]:
    by_tool: dict[str, int] = defaultdict(int)
    by_code: dict[str, int] = defaultdict(int)
    for result in results:
        for round_data in result.get("rounds", []):
            for event in round_data.get("events", []):
                tool = event.get("tool") or {}
                failed = tool.get("status") in {"error", "failed"} or tool.get(
                    "error_code"
                )
                if event.get("event_type") != "tool_finished" or not failed:
                    continue
                by_tool[str(tool.get("tool_name") or "unknown")] += 1
                by_code[str(tool.get("error_code") or "NO_CODE")] += 1
    return dict(sorted(by_tool.items())), dict(sorted(by_code.items()))


def _tool_outcome_totals(results: list[dict]) -> dict[str, int]:
    totals: dict[str, int] = defaultdict(int)
    for result in results:
        for name, count in result.get("tool_outcomes", {}).items():
            totals[str(name)] += int(count)
    return dict(sorted(totals.items()))


def _check_rate(results: list[dict], check_id: str) -> float | None:
    checks = [
        check
        for result in results
        for check in result.get("oracle", {}).get("checks", [])
        if check.get("id") == check_id
    ]
    return _mean([1.0 if check.get("pass") else 0.0 for check in checks])


def _event_count(results: list[dict], event_type: str) -> int:
    return sum(
        event.get("event_type") == event_type
        for result in results
        for round_data in result.get("rounds") or []
        for event in round_data.get("events") or []
    )


def _token_usage(results: list[dict]) -> dict[str, int | float | None]:
    runs = [
        round_data.get("run") or {}
        for result in results
        for round_data in result.get("rounds") or []
    ]
    input_tokens = sum(int(run.get("input_tokens", 0) or 0) for run in runs)
    cached_input_tokens = sum(
        int(run.get("cached_input_tokens", 0) or 0) for run in runs
    )
    output_tokens = sum(int(run.get("output_tokens", 0) or 0) for run in runs)
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_input_tokens,
        "uncached_input_tokens": input_tokens - cached_input_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": sum(
            int(run.get("reasoning_tokens", 0) or 0) for run in runs
        ),
        "total_tokens": input_tokens + output_tokens,
        "model_calls": sum(int(run.get("model_calls", 0) or 0) for run in runs),
        "cache_hit_rate": (
            round(cached_input_tokens / input_tokens, 4) if input_tokens else None
        ),
    }


def build_report(store: RunStore, manifest: dict) -> dict:
    cases = store.case_results("harness_bench")
    skill_cases = store.case_results("skill_harness")
    tool_calls = sum(int(item.get("tool_calls", 0)) for item in cases)
    tool_errors = sum(int(item.get("tool_errors", 0)) for item in cases)
    with_errors = [item for item in cases if item.get("tool_errors", 0)]
    without_errors = [item for item in cases if not item.get("tool_errors", 0)]
    tag_scores = _tag_scores(cases)
    comparable_tags = {
        tag: value for tag, value in tag_scores.items() if value["case_count"] >= 2
    }
    weakest = sorted(
        comparable_tags.items(), key=lambda item: (item[1]["score"], item[0])
    )[:8]
    strongest = sorted(
        comparable_tags.items(),
        key=lambda item: (-item[1]["score"], item[0]),
    )[:8]
    lowest_cases = [
        {
            "case_id": item["case_id"],
            "title": item["title"],
            "score": float(item["score"]),
            "tool_errors": int(item.get("tool_errors", 0)),
        }
        for item in sorted(cases, key=lambda item: float(item["score"]))[:10]
    ]
    errors_by_tool, errors_by_code = _tool_error_breakdown(cases)
    skill_errors_by_tool, skill_errors_by_code = _tool_error_breakdown(skill_cases)
    report = {
        "run_id": store.root.name,
        "suite": manifest["suite"],
        "profiles": manifest["profiles"],
        "thinking": manifest["thinking"],
        "source_commits": manifest["source_commits"],
        "completed_cases": len(cases),
        "completed_by_benchmark": {
            "harness_bench": len(cases),
            "skill_harness": len(skill_cases),
        },
        "token_usage": {
            "all": _token_usage(cases + skill_cases),
            "harness_bench": _token_usage(cases),
            "skill_harness": _token_usage(skill_cases),
        },
        "scores": {
            "outcome_score": _mean([float(item["score"]) for item in cases]),
            "perfect_cases": sum(float(item["score"]) == 1 for item in cases),
            "zero_cases": sum(float(item["score"]) == 0 for item in cases),
            "score_bands": _score_bands(cases),
            "tool_calls": tool_calls,
            "tool_errors": tool_errors,
            "tool_error_rate": (
                round(tool_errors / tool_calls, 4) if tool_calls else None
            ),
            "tool_errors_by_tool": errors_by_tool,
            "tool_errors_by_code": errors_by_code,
            "tool_outcomes": _tool_outcome_totals(cases),
            "cases_with_tool_errors": len(with_errors),
            "score_with_tool_errors": _mean(
                [float(item["score"]) for item in with_errors]
            ),
            "score_without_tool_errors": _mean(
                [float(item["score"]) for item in without_errors]
            ),
            "by_tag": tag_scores,
            "strongest_repeated_tags": dict(strongest),
            "weakest_repeated_tags": dict(weakest),
            "lowest_cases": lowest_cases,
            "skill_harness": {
                "outcome_score": _mean(
                    [float(item["score"]) for item in skill_cases]
                ),
                "perfect_cases": sum(
                    float(item["score"]) == 1 for item in skill_cases
                ),
                "load_events": _event_count(skill_cases, "skill_activated"),
                "load_rate": _check_rate(skill_cases, "skill_loaded"),
                "invoke_rate": _check_rate(skill_cases, "invoke_skill"),
                "real_path_rate": _check_rate(skill_cases, "real_paths"),
                "script_execution_rate": _check_rate(
                    skill_cases, "script_execution"
                ),
                "language_rate": _check_rate(
                    skill_cases, "response_language"
                ),
                "missing_resource_rate": _check_rate(
                    skill_cases, "missing_read"
                ),
                "project_install_rate": _check_rate(
                    skill_cases, "installer_script"
                ),
                "powershell_rate": _check_rate(
                    skill_cases, "powershell_adaptation"
                ),
                "activation_barrier_rate": _check_rate(
                    skill_cases, "activation_barrier"
                ),
                "file_unchanged_rate": _check_rate(
                    skill_cases, "file_unchanged"
                ),
                "exact_edit_rate": _check_rate(
                    skill_cases, "exact_edit"
                ),
                "skill_selection_rate": _check_rate(
                    skill_cases, "skill_selection"
                ),
                "tool_calls": sum(
                    int(item.get("tool_calls", 0)) for item in skill_cases
                ),
                "tool_errors": sum(
                    int(item.get("tool_errors", 0)) for item in skill_cases
                ),
                "tool_errors_by_tool": skill_errors_by_tool,
                "tool_errors_by_code": skill_errors_by_code,
                "tool_outcomes": _tool_outcome_totals(skill_cases),
                "by_tag": _tag_scores(skill_cases),
            },
        },
        "measurement_boundary": (
            "使用 Harness-Bench 官方任务、fixtures、hooks 与程序化 oracle，"
            "通过 ProvenAct API 适配执行；这里报告 outcome score，"
            "不等同于官方 proxy process score。"
        ),
    }
    write_json(store.root / "summary.json", report)
    (store.root / "summary.md").write_text(_markdown(report), encoding="utf-8")
    return report


def _score(value) -> str:
    return "N/A" if value is None else f"{value:.4f}"


def _integer(value: int) -> str:
    return f"{value:,}"


def _percentage(value) -> str:
    return "N/A" if value is None else f"{value:.2%}"


def _tag_lines(items: dict[str, dict]) -> list[str]:
    return [
        f"| `{tag}` | {_score(value['score'])} | {value['case_count']} |"
        for tag, value in items.items()
    ]


def _markdown(report: dict) -> str:
    scores = report["scores"]
    target = report["profiles"]["target"]
    thinking = report["thinking"]["target"]
    usage = report["token_usage"]
    total_usage = usage["all"]
    lines = [
        f"# Harness 评测结论：{report['run_id']}",
        "",
        f"- 模型：`{target['model']}`（profile `{target['id']}`）",
        (
            f"- 思考强度：`{thinking['requested']}` → "
            f"`{thinking.get('effective_reasoning_effort', 'unknown')}`"
        ),
        "",
        "## Token 与缓存",
        "",
        (
            f"- 总 Token：**{_integer(total_usage['total_tokens'])}**；"
            f"输入：**{_integer(total_usage['input_tokens'])}**；"
            f"输出：**{_integer(total_usage['output_tokens'])}**"
        ),
        (
            f"- 缓存输入：**{_integer(total_usage['cached_input_tokens'])}**；"
            f"未缓存输入：**{_integer(total_usage['uncached_input_tokens'])}**；"
            f"缓存命中率：**{_percentage(total_usage['cache_hit_rate'])}**"
        ),
        (
            f"- Reasoning Token：**{_integer(total_usage['reasoning_tokens'])}**；"
            f"模型调用：**{_integer(total_usage['model_calls'])}**"
        ),
        "",
        "| 评测集 | 输入 Token | 缓存输入 | 输出 Token | 总 Token | 缓存命中率 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
        *[
            (
                f"| `{name}` | {_integer(values['input_tokens'])} | "
                f"{_integer(values['cached_input_tokens'])} | "
                f"{_integer(values['output_tokens'])} | "
                f"{_integer(values['total_tokens'])} | "
                f"{_percentage(values['cache_hit_rate'])} |"
            )
            for name, values in usage.items()
            if name != "all"
        ],
        "",
    ]
    skill = scores["skill_harness"]
    if report["completed_by_benchmark"]["skill_harness"]:
        lines.extend(
            [
                "## Skill-Harness 回归",
                "",
                (
                    f"- 有效用例："
                    f"**{report['completed_by_benchmark']['skill_harness']}**"
                ),
                f"- Outcome score：**{_score(skill['outcome_score'])}**",
                f"- 完全通过：**{skill['perfect_cases']}**",
                f"- Skill 加载事件：**{skill['load_events']}**",
                f"- Skill 加载率：**{_score(skill['load_rate'])}**",
                f"- `invoke_skill` 调用率：**{_score(skill['invoke_rate'])}**",
                f"- 激活屏障通过率：**{_score(skill['activation_barrier_rate'])}**",
                f"- `file_unchanged` 通过率：**{_score(skill['file_unchanged_rate'])}**",
                f"- 精确编辑链通过率：**{_score(skill['exact_edit_rate'])}**",
                f"- 多 Skill 选择通过率：**{_score(skill['skill_selection_rate'])}**",
                (
                    f"- 工具调用：**{skill['tool_calls']}**；"
                    f"错误：**{skill['tool_errors']}**"
                ),
                "",
            ]
        )
    if not report["completed_cases"]:
        return "\n".join(lines)
    lines.extend(
        [
        "## Harness-Bench 总览",
        "",
        f"- 有效用例：**{report['completed_cases']}**",
        f"- Outcome score：**{_score(scores['outcome_score'])}**",
        (
            f"- 完全通过：**{scores['perfect_cases']}**；"
            f"零分：**{scores['zero_cases']}**"
        ),
        (
            f"- 工具调用：**{scores['tool_calls']}**；错误："
            f"**{scores['tool_errors']}**；工具错误率："
            f"**{_score(scores['tool_error_rate'])}**"
        ),
        "",
        "## Harness-Bench 结论",
        "",
        (
            f"在本次 {report['completed_cases']} 项选择内，harness 的总体 outcome score "
            f"为 {_score(scores['outcome_score'])}；只有 "
            f"{scores['perfect_cases']}/{report['completed_cases']} 个用例完全通过。"
        ),
        (
            "工具调用失败与低分明显相关：有工具错误的任务平均分为 "
            f"{_score(scores['score_with_tool_errors'])}，无工具错误的任务平均分为 "
            f"{_score(scores['score_without_tool_errors'])}。Shell 命令非零退出单列为 "
            "`command_nonzero`，不再计作工具协议错误。"
        ),
        (
            "优势集中在本地 HTTP/工作区、多模态、长任务状态与浏览器类流程；"
            "薄弱点集中在软件工程修复、pytest/测试、批量文件变换、"
            "DOM 抽取以及需要完整接口兼容的项目级任务。"
        ),
        (
            "优先改进方向：降低工具参数/执行错误；增强失败后的验证与迭代修复；"
            "对代码任务强制执行“检查现状→最小修改→运行测试→读取失败→再次修复”的闭环。"
        ),
        "",
        "## 分数分布",
        "",
        "| 分数段 | 用例数 |",
        "| --- | ---: |",
        ]
    )
    lines.extend(
        f"| {band} | {count} |" for band, count in scores["score_bands"].items()
    )
    lines.extend(
        [
            "",
            "## 工具错误构成",
            "",
            "| 工具 | 错误事件数 |",
            "| --- | ---: |",
            *[
                f"| `{tool}` | {count} |"
                for tool, count in scores["tool_errors_by_tool"].items()
            ],
            "",
            "| 错误码 | 事件数 |",
            "| --- | ---: |",
            *[
                f"| `{code}` | {count} |"
                for code, count in scores["tool_errors_by_code"].items()
            ],
            "",
            "| 工具结果分类 | 事件数 |",
            "| --- | ---: |",
            *[
                f"| `{outcome}` | {count} |"
                for outcome, count in scores["tool_outcomes"].items()
            ],
            "",
            "## 重复标签中的强项",
            "",
            "| 标签 | 平均分 | 用例数 |",
            "| --- | ---: | ---: |",
            *_tag_lines(scores["strongest_repeated_tags"]),
            "",
            "## 重复标签中的弱项",
            "",
            "| 标签 | 平均分 | 用例数 |",
            "| --- | ---: | ---: |",
            *_tag_lines(scores["weakest_repeated_tags"]),
            "",
            "## 最低分用例",
            "",
            "| 用例 | 分数 | 工具错误 |",
            "| --- | ---: | ---: |",
        ]
    )
    lines.extend(
        f"| `{item['case_id']}` | {_score(item['score'])} | {item['tool_errors']} |"
        for item in scores["lowest_cases"]
    )
    lines.extend(
        ["", "## 测量边界", "", report["measurement_boundary"], ""]
    )
    return "\n".join(lines)
